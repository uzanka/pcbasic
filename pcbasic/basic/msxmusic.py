"""
PC-BASIC - msxmusic.py
MSX-BASIC style PLAY with MSX-MUSIC (YM2413 FM, 9 channels) and PSG (3 channels)

(c) 2026
This file is released under the GNU GPL version 3 or later.

Supported
---------
CALL MUSIC [(mode, 0, n1, n2, ..., n9)]
PLAY [#device,] mml1 [, mml2 ...]
    device 0 (or omitted): PSG, up to 3 strings
    device 2 or 3        : MSX-MUSIC. Strings 1..k are FM melody strings (k = number of arguments
                           of CALL MUSIC), string k+1 is the rhythm string (mode 1 only),
                           the three strings after that are the PSG strings.
MML: A-G (# + -) [length] [.], N, R, O, < >, L, T, V, Q (FM), S M (PSG; accepted, not rendered),
     @voice, @V, @W (FM), Y register,value (FM), X string; and =variable; parameters,
     & (tie), {...}n (tuplet)

Rhythm (CALL MUSIC mode 1): the string after the melody strings is the FM rhythm string.
    B S M C H = bass drum, snare, tom-tom, cymbal, hi-hat (several letters play together, `!`
    accents the preceding one), followed by a number n: wait an n-th note. R, L, T, V, @A, Y, X and
    =variable; work as in melody strings. FM channels 7-9 are used for the rhythm section.

Not supported (yet): MIDI, PSG hardware envelope / noise, CALL VOICE.
"""

import time
from collections import deque

from ..compat import iterchar
from .base import error
from .base import signals
from .base.tokens import DIGITS
from . import mlparser
from . import values as _values


# number of FM channels / melody channels in the two modes
FM_CHANNELS = 9
MELODY_CHANNELS = (9, 6)
PSG_VOICES = 3
# maximum number of MML strings in one PLAY: 9 FM + 1 rhythm + 3 PSG
MAX_STRINGS = 13
# size of the MML queue per string, in characters (as in MSX-BASIC)
QUEUE_CHARS = 128

# semitone offsets within the octave
_NOTE_BASE = {b'C': 0, b'D': 2, b'E': 4, b'F': 5, b'G': 7, b'A': 9, b'B': 11}
# rhythm instruments: MML letter -> bit of OPLL register 0x0e
_DRUMS = {b'B': 0x10, b'S': 0x08, b'M': 0x04, b'C': 0x02, b'H': 0x01}
# attenuation registers of the rhythm instruments, in the order bass, snare, tom, cymbal, hi-hat
_DRUM_ORDER = (0x10, 0x08, 0x04, 0x02, 0x01)
# default F-numbers/blocks of the rhythm channels (registers 0x16-0x18 and 0x26-0x28)
_RHYTHM_PITCH = ((0x16, 0x20), (0x26, 0x05), (0x17, 0x50), (0x27, 0x01), (0x18, 0xc0), (0x28, 0x01))
# FM channel (0-based) whose timeline carries the rhythm section; the bass drum is channel 7
RHYTHM_CHANNEL = 6
RHYTHM_ENABLE = 0x20
# YM2413 F-number for C..B; octave n (1..8) uses block n-1
_FNUM = (173, 183, 194, 205, 217, 230, 244, 259, 274, 291, 308, 326)

# optional extra voices @16..@63 as 8-byte OPLL instrument data; may be filled by the user.
# voices without data fall back to the user instrument (@0)
EXTRA_VOICES = {}

# the user instrument @0 is initialised to the built-in piano
_DEFAULT_USER_VOICE = (0x03, 0x01, 0x9a, 0x04, 0xf3, 0xf3, 0x13, 0xf3)

# upper bound for the number of commands executed per string (guards against X recursion)
_MAX_COMMANDS = 20000


###############################################################################
# MML state and compiler

class MMLState(object):
    """State of one MML string that persists between PLAY statements."""

    def __init__(self):
        """Initialise to MSX defaults."""
        self.octave = 4
        self.length = 4
        self.tempo = 120
        self.volume = 8
        # FM attenuation register value (0 = loudest)
        self.att = 15 - 8
        self.quant = 8
        self.voice = 0
        # FM rhythm: attenuation of accented instruments (@A 15)
        self.accent_att = 0
        self.env_shape = 0
        self.env_period = 255


class _Item(object):
    """Compiled MML event."""

    __slots__ = ('kind', 'pitch', 'on', 'off', 'chars', 'voice', 'att', 'volume', 'tie', 'reg', 'val', 'acc_att')

    def __init__(self, kind, **kwargs):
        self.kind = kind
        self.pitch = 0
        self.on = 0.
        self.off = 0.
        self.chars = 0
        self.voice = 0
        self.att = 0
        self.volume = 0
        self.tie = False
        self.reg = 0
        self.val = 0
        self.acc_att = 0
        for key, val in kwargs.items():
            setattr(self, key, val)

    @property
    def duration(self):
        return self.on + self.off


class MMLCompiler(object):
    """Translate one MSX MML string into a list of timed events."""

    def __init__(self, memory, vals, state, is_fm, rhythm=False):
        self._memory = memory
        self._values = vals
        self._state = state
        self._fm = is_fm
        self._rhythm = rhythm
        self.items = []
        self._acc = 0
        self._commands = 0

    def compile(self, mml):
        """Compile an MML string; the compiler state is updated in place."""
        self._run(mml, None)
        return self.items

    # helpers

    @staticmethod
    def _opt_number(mmls):
        """Parse a number if there is one (literal or =variable;), else return None."""
        c = mmls.skip_blank()
        if c and (c in DIGITS or c == b'='):
            return mmls.parse_number()
        return None

    @staticmethod
    def _dots(mmls):
        factor = 1.
        while mmls.skip_blank_read_if((b'.',)):
            factor *= 1.5
        return factor

    def _seconds(self, denominator, dots):
        return 240. / self._state.tempo / denominator * dots

    def _add(self, item):
        item.chars = self._acc
        self._acc = 0
        self.items.append(item)

    def _add_note(self, pitch, seconds):
        st = self._state
        if not 0 <= pitch <= 95:
            raise error.BASICError(error.IFC)
        if self._fm and st.quant < 8:
            on = seconds * st.quant / 8.
        else:
            on = seconds
        off = seconds - on
        last = self.items[-1] if self.items else None
        if last is not None and last.kind == 'note' and last.tie and last.pitch == pitch:
            # tied notes of equal pitch are one long note
            last.tie = False
            last.on += on
            last.off = off
            last.chars += self._acc
            self._acc = 0
            return
        self._add(_Item(
            'note', pitch=pitch, on=on, off=off, voice=st.voice, att=st.att, volume=st.volume
        ))

    def _add_rest(self, seconds):
        if seconds > 0:
            self._add(_Item('rest', on=seconds))

    # main loop

    def _run(self, mml, fixed):
        """Run the compiler on a string; `fixed` is the fraction of a whole note per note in a tuplet."""
        st = self._state
        mmls = mlparser.MLParser(mml, self._memory, self._values)
        while True:
            self._commands += 1
            if self._commands > _MAX_COMMANDS:
                raise error.BASICError(error.IFC)
            start = mmls.tell()
            c = mmls.skip_blank_read().upper()
            if c == b'':
                break
            if c == b';':
                # absorb one semicolon
                c = mmls.skip_blank_read().upper()
                if c == b'':
                    break
            if c == b'X':
                sub = mmls.parse_string()
                self._acc += mmls.tell() - start
                pos = mmls.tell()
                rest = mmls.read()
                mmls.seek(pos)
                mmls.truncate()
                mmls.write(sub)
                mmls.write(rest)
                mmls.seek(pos)
                continue
            if self._rhythm and c in _DRUMS:
                self._drums(mmls, c)
            elif c in _NOTE_BASE and not self._rhythm:
                self._note(mmls, c, fixed)
            elif c == b'N' and not self._rhythm:
                number = mmls.parse_number()
                error.range_check(0, 96, number)
                if fixed is not None:
                    seconds = 240. / st.tempo * fixed
                    self._dots(mmls)
                else:
                    seconds = self._seconds(st.length, self._dots(mmls))
                if number == 0:
                    self._add_rest(seconds)
                else:
                    self._add_note(number - 1, seconds)
            elif c == b'R':
                length = self._opt_number(mmls)
                if length is not None:
                    error.range_check(1, 64, length)
                dots = self._dots(mmls)
                if fixed is not None:
                    seconds = 240. / st.tempo * fixed
                else:
                    seconds = self._seconds(length or st.length, dots)
                self._add_rest(seconds)
            elif c == b'O':
                octave = mmls.parse_number()
                error.range_check(1, 8, octave)
                st.octave = octave
            elif c == b'>':
                st.octave = min(8, st.octave + 1)
            elif c == b'<':
                st.octave = max(1, st.octave - 1)
            elif c == b'L':
                length = mmls.parse_number(default=st.length)
                error.range_check(1, 64, length)
                st.length = length
            elif c == b'T':
                tempo = mmls.parse_number(default=st.tempo)
                error.range_check(32, 255, tempo)
                st.tempo = tempo
            elif c == b'V':
                vol = mmls.parse_number(default=st.volume)
                error.range_check(0, 15, vol)
                st.volume = vol
                st.att = 15 - vol
            elif c == b'Q':
                if not self._fm:
                    raise error.BASICError(error.IFC)
                quant = mmls.parse_number(default=st.quant)
                error.range_check(1, 8, quant)
                st.quant = quant
            elif c == b'S':
                if self._fm:
                    raise error.BASICError(error.IFC)
                shape = mmls.parse_number(default=st.env_shape)
                error.range_check(0, 15, shape)
                st.env_shape = shape
            elif c == b'M':
                if self._fm:
                    raise error.BASICError(error.IFC)
                period = mmls.parse_number(default=st.env_period)
                error.range_check(1, 65535, period)
                st.env_period = period
            elif c == b'@':
                self._at_command(mmls, fixed)
            elif c == b'Y':
                reg = mmls.parse_number()
                mmls.require_read((b',',), err=error.IFC)
                val = mmls.parse_number()
                error.range_check(0, 255, reg, val)
                if self._fm:
                    self._add(_Item('reg', reg=reg, val=val))
            elif c == b'&':
                last = self.items[-1] if self.items else None
                if last is not None and last.kind == 'note':
                    # a tied note sounds for its full length
                    last.tie = True
                    last.on += last.off
                    last.off = 0.
            elif c == b'{' and not self._rhythm:
                self._tuplet(mmls)
            else:
                raise error.BASICError(error.IFC)
            self._acc += mmls.tell() - start

    def _note(self, mmls, letter, fixed):
        st = self._state
        pitch = (st.octave - 1) * 12 + _NOTE_BASE[letter]
        if mmls.skip_blank_read_if((b'#', b'+')):
            pitch += 1
        elif mmls.skip_blank_read_if((b'-',)):
            pitch -= 1
        length = self._opt_number(mmls)
        if length is not None:
            error.range_check(1, 64, length)
        dots = self._dots(mmls)
        if fixed is not None:
            seconds = 240. / st.tempo * fixed
        else:
            seconds = self._seconds(length or st.length, dots)
        self._add_note(pitch, seconds)

    def _drums(self, mmls, letter):
        """Parse a group of rhythm instruments followed by the length to wait."""
        st = self._state
        mask = accent = 0
        while True:
            mask |= _DRUMS[letter]
            if mmls.skip_blank_read_if((b'!',)):
                accent |= _DRUMS[letter]
            nxt = mmls.skip_blank().upper()
            if nxt and nxt in _DRUMS:
                mmls.read(1)
                letter = nxt
                continue
            break
        length = self._opt_number(mmls)
        if length is not None:
            error.range_check(1, 64, length)
        dots = self._dots(mmls)
        seconds = self._seconds(length or st.length, dots)
        self._add(_Item('drum', reg=mask, val=accent, on=seconds, att=st.att, acc_att=st.accent_att))

    def _at_command(self, mmls, fixed):
        st = self._state
        if not self._fm:
            raise error.BASICError(error.IFC)
        c = mmls.skip_blank().upper()
        if c == b'V':
            mmls.read(1)
            fine = mmls.parse_number()
            error.range_check(0, 127, fine)
            st.att = (127 - fine) // 8
        elif c == b'W':
            mmls.read(1)
            length = self._opt_number(mmls)
            if length is not None:
                error.range_check(1, 64, length)
            seconds = self._seconds(length or st.length, 1.)
            last = self.items[-1] if self.items else None
            if last is not None and last.kind == 'note':
                # keep the state of the previous note for a while longer
                last.on += last.off + seconds
                last.off = 0.
            else:
                self._add_rest(seconds)
        elif c == b'A':
            # volume of accented rhythm instruments (no effect in melody strings)
            mmls.read(1)
            accent = mmls.parse_number()
            error.range_check(0, 15, accent)
            st.accent_att = 15 - accent
        else:
            voice = mmls.parse_number()
            error.range_check(0, 63, voice)
            st.voice = voice

    def _tuplet(self, mmls):
        """Parse {notes}n: evenly divide the length of one n-th note over the notes."""
        st = self._state
        body = []
        while True:
            d = mmls.read(1)
            if d == b'':
                raise error.BASICError(error.IFC)
            if d == b'}':
                break
            body.append(d)
        body = b''.join(body)
        length = self._opt_number(mmls)
        if length is not None:
            error.range_check(1, 64, length)
        length = length or st.length
        count = self._count_notes(body)
        if count:
            self._run(body, 1. / (length * count))

    @staticmethod
    def _count_notes(body):
        """Count notes and rests in a tuplet body."""
        count = 0
        in_var = False
        for ch in iterchar(body.upper()):
            if in_var:
                if ch == b';':
                    in_var = False
                continue
            if ch == b'=':
                in_var = True
            elif ch in (b'A', b'B', b'C', b'D', b'E', b'F', b'G', b'N', b'R'):
                count += 1
        return count


###############################################################################
# player

class MSXPlayer(object):
    """MSX-BASIC PLAY state: MSX-MUSIC initialisation, strings and queues."""

    def __init__(self, sound):
        """Initialise."""
        self._sound = sound
        self._initialised = False
        self._mode = 1
        # channel allocation: number of FM channels for each melody string
        self._alloc = []
        # chip channels used by each melody string
        self._channels = []
        self._rr = []
        self._states = {}
        self._rhythm_att = {}
        self.reset_state()
        self._clear_queues()

    # state handling

    def reset_state(self):
        """Reset MML state of all strings to the defaults (also done by BEEP)."""
        self._states = {}
        self._rhythm_att = {bit: 7 for bit in _DRUM_ORDER}

    def _state(self, key):
        try:
            return self._states[key]
        except KeyError:
            self._states[key] = MMLState()
            return self._states[key]

    def _clear_queues(self):
        self._string_end = {}
        self._chan_end = [0.] * FM_CHANNELS
        # (end, start, writes, duration) per FM channel, for PLAY() and rebuild
        self._fm_items = [deque() for _ in range(FM_CHANNELS)]
        self._chars = {}

    @property
    def initialised(self):
        """CALL MUSIC has been executed."""
        return self._initialised

    def stop(self):
        """Stop all sound; the MML state and the CALL MUSIC set-up remain."""
        self._clear_queues()
        self._rr = [0] * len(self._alloc)

    # CALL MUSIC

    def call_music(self, args):
        """CALL MUSIC [(mode, 0, ch1, ..., ch9)]."""
        params = list(args)
        if not params:
            mode, alloc = 1, [1, 1, 1]
        else:
            mode = _values.to_int(params[0]) if params[0] is not None else 0
            error.range_check(0, 1, mode)
            if len(params) > 1 and params[1] is not None:
                error.range_check(0, 1, _values.to_int(params[1]))
            alloc = [
                0 if p is None else _values.to_int(p) for p in params[2:]
            ]
            if len(alloc) > FM_CHANNELS:
                raise error.BASICError(error.IFC)
            if not alloc:
                alloc = [1] * MELODY_CHANNELS[mode]
            for n in alloc:
                error.range_check(0, FM_CHANNELS, n)
            if sum(alloc) > MELODY_CHANNELS[mode]:
                raise error.BASICError(error.IFC)
        self._sound.stop_all_sound()
        self._mode = mode
        self._alloc = alloc
        self._channels = []
        base = 0
        for n in alloc:
            self._channels.append(list(range(base, base + n)))
            base += n
        self._rr = [0] * len(alloc)
        self.reset_state()
        self._initialised = True
        # chip initialisation: user instrument, default volume
        init = [(0, tuple(enumerate(_DEFAULT_USER_VOICE)), 0.)]
        for ch in range(FM_CHANNELS):
            init.append((ch, ((0x30 + ch, 0x0f), (0x20 + ch, 0)), 0.))
        if mode == 1:
            # rhythm mode: channels 7-9 become bass drum, hi-hat/snare and tom-tom/cymbal
            init.append((RHYTHM_CHANNEL, _RHYTHM_PITCH + (
                (0x36, 0x07), (0x37, 0x77), (0x38, 0x77), (0x0e, RHYTHM_ENABLE),
            ), 0.))
        else:
            init.append((RHYTHM_CHANNEL, ((0x0e, 0x00),), 0.))
        self._put_fm(init)

    # PLAY

    def play(self, args):
        """PLAY [#device,] strings."""
        device = next(args)
        mml_list = [_values.to_string_or_none(arg) for arg in args]
        device = 0 if device is None else _values.to_int(device)
        # work out the role of each string
        jobs = []
        if device == 0:
            if len(mml_list) > PSG_VOICES:
                raise error.BASICError(error.IFC)
            for idx, mml in enumerate(mml_list):
                jobs.append((('psg', idx), idx, mml))
        elif device in (2, 3):
            if not self._initialised:
                raise error.BASICError(error.IFC)
            nmel = len(self._alloc)
            if len(mml_list) > nmel + 1 + PSG_VOICES:
                raise error.BASICError(error.IFC)
            for idx, mml in enumerate(mml_list):
                if idx < nmel:
                    jobs.append((('fm', idx), idx, mml))
                elif idx == nmel:
                    # the rhythm string only exists in mode 1
                    if mml and self._mode == 0:
                        raise error.BASICError(error.IFC)
                    jobs.append((('rhythm', 0), 0, mml))
                else:
                    jobs.append((('psg', idx - nmel - 1), idx - nmel - 1, mml))
        else:
            # 1 would be MSX-MIDI
            raise error.BASICError(error.IFC)
        jobs = [(key, idx, mml) for key, idx, mml in jobs if mml]
        if not jobs:
            return
        # the MML queues are 128 characters per string: wait for room
        self._wait_for_room(jobs)
        now = time.time()
        fm_items = []
        psg_events = []
        for key, idx, mml in jobs:
            kind = key[0]
            is_fm = kind in ('fm', 'rhythm')
            if kind == 'fm' and not self._channels[idx]:
                continue
            state = self._state(key)
            compiler = MMLCompiler(
                self._sound._memory, self._sound._values, state, is_fm, rhythm=(kind == 'rhythm')
            )
            items = compiler.compile(mml)
            start = max(self._string_end.get(key, 0.), now)
            if kind == 'fm':
                end = self._schedule_fm(idx, key, items, start, now, fm_items)
            elif kind == 'rhythm':
                end = self._schedule_rhythm(key, items, start, now, fm_items)
            else:
                end = self._schedule_psg(idx, key, items, start, psg_events)
            self._string_end[key] = end
        if fm_items:
            self._put_fm(fm_items)
        for freq, dur, voice, volume in psg_events:
            self._sound.emit_tone(freq, dur, 1, False, voice, volume)

    def _wait_for_room(self, jobs):
        while True:
            now = time.time()
            full = False
            for key, _, mml in jobs:
                need = min(len(mml), QUEUE_CHARS)
                if self._remaining_chars(key, now) + need > QUEUE_CHARS:
                    full = True
            if not full:
                return
            self._sound._queues.wait()

    def _remaining_chars(self, key, now):
        queue = self._chars.get(key)
        if not queue:
            return 0
        while queue and queue[0][0] <= now:
            queue.popleft()
        return sum(chars for _, chars in queue)

    def _account_chars(self, key, end, chars):
        self._chars.setdefault(key, deque()).append((end, chars))

    def _schedule_psg(self, idx, key, items, start, events):
        t = start
        voice = idx
        for item in items:
            if item.kind == 'rest':
                events.append((0, item.on, voice, 0))
                t += item.on
            elif item.kind == 'note':
                freq = 440. * 2. ** ((item.pitch - 45) / 12.)
                dur = item.on + item.off
                events.append((freq, dur, voice, item.volume))
                t += dur
            self._account_chars(key, t, item.chars)
        return t

    def _schedule_fm(self, idx, key, items, start, now, out):
        chans = self._channels[idx]
        t = start
        for item in items:
            if item.kind == 'rest':
                t += item.on
            elif item.kind == 'reg':
                self._append_fm(chans[0], t, now, ((item.reg, item.val),), 0., (), 0., out)
            else:
                ch = chans[self._rr[idx] % len(chans)]
                self._rr[idx] += 1
                block, note = divmod(item.pitch, 12)
                fnum = _FNUM[note]
                hi = (block << 1) | (fnum >> 8)
                inst, extra = self._voice(item.voice)
                on = tuple(extra) + (
                    (0x30 + ch, (inst << 4) | item.att),
                    (0x10 + ch, fnum & 0xff),
                    (0x20 + ch, 0x10 | hi),
                )
                off = ((0x20 + ch, hi),)
                self._append_fm(ch, t, now, on, item.on, off, item.off, out)
                t += item.on + item.off
            self._account_chars(key, t, item.chars)
        return t

    def _schedule_rhythm(self, key, items, start, now, out):
        """Rhythm beats: key-on of the instruments in register 0x0e, on the FM channel 7 timeline."""
        ch = RHYTHM_CHANNEL
        t = start
        for item in items:
            if item.kind == 'rest':
                t += item.on
            elif item.kind == 'reg':
                self._append_fm(ch, t, now, ((item.reg, item.val),), 0., (), 0., out)
            elif item.kind == 'drum':
                for bit in _DRUM_ORDER:
                    if item.reg & bit:
                        self._rhythm_att[bit] = item.acc_att if item.val & bit else item.att
                att = self._rhythm_att
                on = (
                    # (re-)assert rhythm mode first: it is lost when sound is stopped
                    (0x0e, RHYTHM_ENABLE),
                    (0x36, att[0x10]),
                    (0x37, (att[0x01] << 4) | att[0x08]),
                    (0x38, (att[0x04] << 4) | att[0x02]),
                    (0x0e, RHYTHM_ENABLE | item.reg),
                )
                off = ((0x0e, RHYTHM_ENABLE),)
                self._append_fm(ch, t, now, on, item.on, off, 0., out)
                t += item.on
            self._account_chars(key, t, item.chars)
        return t

    @staticmethod
    def _voice(voice):
        """Return the OPLL instrument number and extra register writes for an MML voice number."""
        if voice <= 15:
            return voice, ()
        data = EXTRA_VOICES.get(voice)
        if data is None:
            return 0, ()
        return 0, tuple(enumerate(data))

    def _append_fm(self, ch, t, now, on_writes, on_dur, off_writes, off_dur, out):
        free = max(self._chan_end[ch], now)
        gap = t - free
        if gap > 1e-6:
            out.append((ch, (), gap))
            self._fm_items[ch].append((t, free, (), gap))
        out.append((ch, on_writes, on_dur))
        self._fm_items[ch].append((t + on_dur, t, on_writes, on_dur))
        if off_writes:
            out.append((ch, off_writes, off_dur))
            self._fm_items[ch].append((t + on_dur + off_dur, t + on_dur, off_writes, off_dur))
        self._chan_end[ch] = max(t, free) + on_dur + off_dur

    def _put_fm(self, items):
        self._sound._queues.audio.put(signals.Event(signals.AUDIO_FM, (tuple(items),)))

    # queries

    def play_fn(self, number):
        """PLAY(n): -1 if voice n is playing; 0 is any voice, 1-3 PSG, 4-12 FM channels 1-9."""
        now = time.time()
        if number == 0:
            playing = any(self.psg_playing(v) for v in range(PSG_VOICES)) or any(
                self.fm_playing(c, now) for c in range(FM_CHANNELS)
            )
        elif 1 <= number <= 3:
            playing = self.psg_playing(number - 1)
        elif 4 <= number <= 12:
            playing = self.fm_playing(number - 4, now)
        else:
            raise error.BASICError(error.IFC)
        return -1 if playing else 0

    def psg_playing(self, voice):
        return self._sound.voice_busy(voice)

    def fm_playing(self, channel, now=None):
        now = time.time() if now is None else now
        queue = self._fm_items[channel]
        while queue and queue[0][0] <= now:
            queue.popleft()
        return bool(queue)

    def rebuild(self):
        """Resend the FM items that have not finished yet (after resuming a session)."""
        now = time.time()
        items = []
        for ch in range(FM_CHANNELS):
            for end, start, writes, dur in self._fm_items[ch]:
                if end <= now:
                    continue
                if start < now:
                    items.append((ch, writes, end - now))
                else:
                    items.append((ch, writes, dur))
        if items:
            self._put_fm(items)
