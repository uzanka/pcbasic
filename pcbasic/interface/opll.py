"""
PC-BASIC - opll.py
YM2413 (OPLL, MSX-MUSIC) FM sound generator

(c) 2026
This file is released under the GNU GPL version 3 or later.

The emulation is a floating-point approximation of the YM2413:
- 9 melodic channels with two operators each
- the 15 built-in instruments plus one user-defined instrument (registers 0x00-0x07)
- ADSR envelopes with key-scale rate / key-scale level, sustain flag, damp phase
- vibrato and tremolo LFOs, modulator feedback, half-sine waveforms
Rhythm mode (register 0x0e): bass drum, snare, tom-tom, cymbal and hi-hat on channels 7-9.

Sound is generated in blocks with numpy. Envelopes and phases are computed per block;
only the feedback loop of the modulator is evaluated sample by sample.
"""

from collections import deque
from math import pi, sin, exp, log

try:
    import numpy as np
except ImportError:
    np = None

# OPLL internal sample rate: 3.579545 MHz / 72
OPLL_CLOCK = 3579545.
OPLL_RATE = OPLL_CLOCK / 72.
# our output sample rate is set by the synthesiser module (44100 Hz); the chip is evaluated directly at it
# and all frequency/time constants are rescaled accordingly.

CHANNELS = 9

###############################################################################
# instrument data

# 15 built-in instruments (index 1..15); index 0 is the user instrument
INSTRUMENTS = (
    (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    (0x61, 0x61, 0x1e, 0x17, 0xf0, 0x7f, 0x00, 0x17),  # 1 Violin
    (0x13, 0x41, 0x16, 0x0e, 0xfd, 0xf4, 0x23, 0x23),  # 2 Guitar
    (0x03, 0x01, 0x9a, 0x04, 0xf3, 0xf3, 0x13, 0xf3),  # 3 Piano
    (0x11, 0x61, 0x0e, 0x07, 0xfa, 0x64, 0x70, 0x17),  # 4 Flute
    (0x22, 0x21, 0x1e, 0x06, 0xf0, 0x76, 0x00, 0x28),  # 5 Clarinet
    (0x21, 0x22, 0x16, 0x05, 0xf0, 0x71, 0x00, 0x18),  # 6 Oboe
    (0x21, 0x61, 0x1d, 0x07, 0x82, 0x80, 0x17, 0x17),  # 7 Trumpet
    (0x23, 0x21, 0x2d, 0x16, 0x90, 0x90, 0x00, 0x07),  # 8 Organ
    (0x21, 0x21, 0x1b, 0x06, 0x64, 0x65, 0x10, 0x17),  # 9 Horn
    (0x21, 0x21, 0x0b, 0x1a, 0x85, 0xa0, 0x70, 0x07),  # 10 Synthesizer
    (0x23, 0x01, 0x83, 0x10, 0xff, 0xb4, 0x10, 0xf4),  # 11 Harpsichord
    (0x97, 0xc1, 0x20, 0x07, 0xff, 0xf4, 0x22, 0x22),  # 12 Vibraphone
    (0x61, 0x00, 0x0c, 0x05, 0xc2, 0xf6, 0x40, 0x44),  # 13 Synthesizer bass
    (0x01, 0x01, 0x56, 0x03, 0xf4, 0xf4, 0x03, 0x02),  # 14 Acoustic bass
    (0x61, 0x41, 0x89, 0x03, 0xf1, 0xf4, 0x13, 0x23),  # 15 Electric guitar
)

# fixed instruments of the rhythm section
RHYTHM_INSTRUMENTS = (
    (0x01, 0x01, 0x18, 0x0f, 0xdf, 0xf8, 0x6a, 0x6d),  # bass drum (channel 7)
    (0x01, 0x01, 0x00, 0x00, 0xc8, 0xd8, 0xa7, 0x68),  # hi-hat (modulator) and snare drum (carrier) (channel 8)
    (0x05, 0x01, 0x00, 0x00, 0xf8, 0xaa, 0x59, 0x55),  # tom-tom (modulator) and cymbal (carrier) (channel 9)
)
# bits of register 0x0e
RHYTHM_ENABLE = 0x20
BASS_DRUM, SNARE_DRUM, TOM_TOM, CYMBAL, HI_HAT = 0x10, 0x08, 0x04, 0x02, 0x01

# frequency multiplier table (MULT field)
_MULT = (0.5, 1., 2., 3., 4., 5., 6., 7., 8., 9., 10., 10., 12., 12., 15., 15.)

# key scale level, attenuation in dB at block 7, indexed by fnum >> 5
_KSL_TAB = (0., 9., 12., 13.875, 15., 16.125, 16.875, 17.625,
            18., 18.75, 19.125, 19.5, 19.875, 20.25, 20.625, 21.)
# KSL field -> shift (3 dB/oct, 1.5 dB/oct, 6 dB/oct); the field order is Yamaha's
_KSL_SHIFT = (None, 1, 2, 0)

# envelope states
_ATTACK, _DECAY, _SUSTAIN, _RELEASE, _DAMP, _SILENT = range(6)

# envelope attenuation range in dB (7-bit EG of 0.375 dB steps = 47.6 dB)
_EG_MAX_DB = 48.
# envelope reference time: full-range release at rate index 4, in seconds
_DECAY_T4 = 20.9
_ATTACK_T4 = 2.83
_EG_CLIP = 0.05  # dB below which the attack is considered finished

# LFO: vibrato 6.4 Hz, tremolo 3.7 Hz
_VIB_HZ = 6.4
_AM_HZ = 3.7
_AM_DEPTH_DB = 4.8
# vibrato depth in cents (+-13.75 cents is the nominal value for the OPLL)
_VIB_CENTS = 13.75

# phase modulation depth of the modulator: 4*pi at full scale
_MOD_INDEX = 4. * pi

# amplitude of a single channel at full level, out of 32767 (signed 16-bit output)
CHANNEL_PEAK = 7000.


class Slot(object):
    """One FM operator."""

    def __init__(self):
        self.phase = 0.
        self.state = _SILENT
        self.att = _EG_MAX_DB
        self.out1 = 0.
        self.out2 = 0.
        # parameters
        self.am = self.vib = self.egt = self.ksr = 0
        self.mult = 1
        self.ksl = 0
        self.tl = 0
        self.wave = 0
        self.ar = self.dr = self.sl = self.rr = 0
        self.fb = 0


class OPLL(object):
    """YM2413 emulation (melodic mode only)."""

    def __init__(self, sample_rate=44100):
        """Initialise the chip."""
        if np is None:
            raise ImportError('numpy is required for FM synthesis')
        self._rate = float(sample_rate)
        self._user = list(INSTRUMENTS[0])
        self._fnum = [0] * CHANNELS
        self._block = [0] * CHANNELS
        self._key = [0] * CHANNELS
        self._sus = [0] * CHANNELS
        self._inst = [0] * CHANNELS
        self._vol = [15] * CHANNELS
        # slots: modulator 0..8, carrier 9..17
        self._mod = [Slot() for _ in range(CHANNELS)]
        self._car = [Slot() for _ in range(CHANNELS)]
        self._lfo_t = 0
        self._regs = {}
        # rhythm mode: enabled flag, key-on bits, raw volume registers 0x36-0x38, noise source
        self._rhythm = False
        self._rbits = 0
        self._rvol = [0, 0, 0]
        self._noise = np.random.RandomState(0x2413)
        for ch in range(CHANNELS):
            self._load_patch(ch)

    # register interface

    def write(self, reg, value):
        """Write a register."""
        value &= 0xff
        if 0x00 <= reg <= 0x07:
            self._user[reg] = value
            # update channels that use the user instrument
            for ch in range(CHANNELS):
                if self._inst[ch] == 0 and not (self._rhythm and ch >= 6):
                    self._load_patch(ch)
        elif reg == 0x0e:
            self._write_rhythm(value)
        elif 0x10 <= reg <= 0x18:
            ch = reg - 0x10
            self._fnum[ch] = (self._fnum[ch] & 0x100) | value
        elif 0x20 <= reg <= 0x28:
            ch = reg - 0x20
            self._fnum[ch] = (self._fnum[ch] & 0xff) | ((value & 1) << 8)
            self._block[ch] = (value >> 1) & 7
            sus = (value >> 5) & 1
            key = (value >> 4) & 1
            self._sus[ch] = sus
            if self._rhythm and ch >= 6:
                # rhythm channels are keyed through register 0x0e
                return
            if key and not self._key[ch]:
                self._key_on(ch)
            elif self._key[ch] and not key:
                self._key_off(ch)
            self._key[ch] = key
        elif 0x30 <= reg <= 0x38:
            ch = reg - 0x30
            inst = value >> 4
            vol = value & 15
            self._vol[ch] = vol
            if self._rhythm and ch >= 6:
                # volumes of the rhythm instruments; the instrument number does not apply
                self._rvol[ch - 6] = value
                return
            if inst != self._inst[ch]:
                self._inst[ch] = inst
                self._load_patch(ch)

    def reset(self):
        """Silence everything and clear the registers."""
        if self._rhythm:
            self._rhythm = False
            self._rbits = 0
            for ch in range(6, CHANNELS):
                self._load_patch(ch)
        for ch in range(CHANNELS):
            self._key[ch] = 0
            for slot in (self._mod[ch], self._car[ch]):
                slot.state = _SILENT
                slot.att = _EG_MAX_DB
                slot.out1 = slot.out2 = 0.

    # internal

    def _patch_bytes(self, ch):
        if self._rhythm and ch >= 6:
            return RHYTHM_INSTRUMENTS[ch - 6]
        inst = self._inst[ch]
        return self._user if inst == 0 else INSTRUMENTS[inst]

    def _load_patch(self, ch):
        p = self._patch_bytes(ch)
        m, c = self._mod[ch], self._car[ch]
        m.am, m.vib, m.egt, m.ksr, m.mult = p[0] >> 7, (p[0] >> 6) & 1, (p[0] >> 5) & 1, (p[0] >> 4) & 1, p[0] & 15
        c.am, c.vib, c.egt, c.ksr, c.mult = p[1] >> 7, (p[1] >> 6) & 1, (p[1] >> 5) & 1, (p[1] >> 4) & 1, p[1] & 15
        m.ksl = p[2] >> 6
        m.tl = p[2] & 63
        c.ksl = p[3] >> 6
        c.wave = (p[3] >> 4) & 1
        m.wave = (p[3] >> 3) & 1
        m.fb = p[3] & 7
        m.ar, m.dr = p[4] >> 4, p[4] & 15
        c.ar, c.dr = p[5] >> 4, p[5] & 15
        m.sl, m.rr = p[6] >> 4, p[6] & 15
        c.sl, c.rr = p[7] >> 4, p[7] & 15

    @staticmethod
    def _slot_on(slot):
        if slot.att < _EG_MAX_DB - 1.:
            slot.state = _DAMP
        else:
            slot.state = _ATTACK
            slot.phase = 0.
            slot.att = _EG_MAX_DB

    @staticmethod
    def _slot_off(slot):
        if slot.state not in (_SILENT, _DAMP):
            slot.state = _RELEASE

    def _key_on(self, ch):
        self._slot_on(self._mod[ch])
        self._slot_on(self._car[ch])

    def _key_off(self, ch):
        self._slot_off(self._mod[ch])
        self._slot_off(self._car[ch])

    def _drum_slots(self, bit):
        """The operators that make up a rhythm instrument."""
        return {
            BASS_DRUM: (self._mod[6], self._car[6]),
            HI_HAT: (self._mod[7],),
            SNARE_DRUM: (self._car[7],),
            TOM_TOM: (self._mod[8],),
            CYMBAL: (self._car[8],),
        }[bit]

    def _write_rhythm(self, value):
        """Register 0x0e: rhythm mode and key-on of the five rhythm instruments."""
        enable = bool(value & RHYTHM_ENABLE)
        if enable != self._rhythm:
            self._rhythm = enable
            for ch in range(6, CHANNELS):
                # melodic keys are released when switching; the patches change
                self._key_off(ch)
                self._key[ch] = 0
                self._load_patch(ch)
            self._rbits = 0
        if not enable:
            return
        bits = value & 0x1f
        for bit in (BASS_DRUM, SNARE_DRUM, TOM_TOM, CYMBAL, HI_HAT):
            was, now = self._rbits & bit, bits & bit
            if now and not was:
                for slot in self._drum_slots(bit):
                    self._slot_on(slot)
            elif was and not now:
                for slot in self._drum_slots(bit):
                    self._slot_off(slot)
        self._rbits = bits

    def _rks(self, ch, slot):
        rks = (self._block[ch] << 1) | (self._fnum[ch] >> 8)
        return rks if slot.ksr else rks >> 2

    def _rate_slope(self, ch, slot, param):
        """Return envelope rate index (0..63) for a 4-bit rate parameter."""
        if param == 0:
            return 0
        return min(63, 4 * param + self._rks(ch, slot))

    def _decay_db_per_sample(self, rate):
        """dB per sample for the decay/release rates."""
        if rate <= 0:
            return 0.
        # time for the full 48 dB range, halved for every +4 in rate index
        t_full = _DECAY_T4 / 2. ** ((rate - 4) / 4.)
        return _EG_MAX_DB / (t_full * self._rate)

    def _attack_tau(self, rate):
        """Time constant (in samples) of the attack, or 0 for instant."""
        if rate <= 0:
            return None
        if rate >= 60:
            return 0.
        t_total = _ATTACK_T4 / 2. ** ((rate - 4) / 4.)
        return t_total * self._rate / log(_EG_MAX_DB / _EG_CLIP)

    def _slot_rate_param(self, ch, slot, is_carrier):
        """Rate parameter of the current slot state (0 means: hold)."""
        st = slot.state
        if st == _ATTACK:
            return slot.ar
        if st == _DECAY:
            return slot.dr
        if st == _SUSTAIN:
            return 0 if slot.egt else slot.rr
        if st == _RELEASE:
            if self._sus[ch] and is_carrier:
                return 5
            if slot.egt:
                return slot.rr
            return 7
        if st == _DAMP:
            return 12
        return 0

    def _envelope(self, ch, slot, is_carrier, n):
        """Return attenuation (dB) array of length n, advancing the slot's state."""
        out = np.empty(n)
        pos = 0
        guard = 0
        while pos < n:
            guard += 1
            st = slot.state
            remaining = n - pos
            if st == _SILENT:
                out[pos:] = _EG_MAX_DB
                slot.att = _EG_MAX_DB
                break
            param = self._slot_rate_param(ch, slot, is_carrier)
            rate = self._rate_slope(ch, slot, param) if param else 0
            if st == _ATTACK:
                tau = self._attack_tau(rate)
                if tau is None:
                    # rate 0: never attacks
                    out[pos:] = slot.att
                    break
                if tau == 0.:
                    slot.att = 0.
                    slot.state = _DECAY
                    continue
                # exponential approach to 0
                decay = exp(-1. / tau)
                a0 = slot.att
                steps = np.arange(1, remaining + 1)
                arr = a0 * decay ** steps
                hit = np.nonzero(arr < _EG_CLIP)[0]
                if len(hit):
                    k = int(hit[0])
                    out[pos:pos + k] = arr[:k]
                    pos += k
                    slot.att = 0.
                    slot.state = _DECAY
                else:
                    out[pos:] = arr
                    slot.att = float(arr[-1])
                    pos = n
                continue
            # linear segments (decay, sustain, release, damp)
            slope = self._decay_db_per_sample(rate) if param else 0.
            if st == _DECAY:
                target = min(_EG_MAX_DB, slot.sl * 3.)
            elif st == _SUSTAIN:
                target = _EG_MAX_DB
            elif st == _DAMP:
                target = _EG_MAX_DB
            else:
                target = _EG_MAX_DB
            a0 = slot.att
            if slope <= 0.:
                out[pos:] = a0
                break
            need = (target - a0) / slope
            if need <= 0:
                steps_to_target = 0
            else:
                steps_to_target = int(need) + 1
            if steps_to_target >= remaining:
                arr = a0 + slope * np.arange(1, remaining + 1)
                out[pos:] = arr
                slot.att = float(arr[-1])
                pos = n
            else:
                k = steps_to_target
                if k > 0:
                    out[pos:pos + k] = a0 + slope * np.arange(1, k + 1)
                    pos += k
                slot.att = float(target)
                if st == _DECAY:
                    slot.state = _SUSTAIN
                elif st == _DAMP:
                    slot.state = _ATTACK
                    slot.phase = 0.
                    slot.att = _EG_MAX_DB
                elif st in (_SUSTAIN, _RELEASE):
                    slot.state = _SILENT
                    slot.att = _EG_MAX_DB
            if guard > 16:
                out[pos:] = slot.att
                break
        return np.minimum(out, _EG_MAX_DB)

    @staticmethod
    def _phases(slot, cps, vib, n):
        """Phase (in cycles) at the start of each of n samples; advances the slot."""
        if slot.vib:
            inc = cps * 2. ** (vib * _VIB_CENTS / 1200.)
        else:
            inc = np.full(n, cps)
        ph = slot.phase + np.cumsum(inc)
        slot.phase = float(ph[-1] % 1.)
        return ph - inc

    def _gen_rhythm(self, n, vib):
        """Hi-hat, snare drum, tom-tom and cymbal (the bass drum is an ordinary channel 7)."""
        hh, sd = self._mod[7], self._car[7]
        tom, cym = self._mod[8], self._car[8]
        base7 = self._fnum[7] * (2 ** self._block[7]) * OPLL_RATE / 2. ** 18
        base8 = self._fnum[8] * (2 ** self._block[8]) * OPLL_RATE / 2. ** 18
        ph_hh = self._phases(hh, base7 * _MULT[hh.mult] / self._rate, vib, n)
        ph_tom = self._phases(tom, base8 * _MULT[tom.mult] / self._rate, vib, n)
        ph_cym = self._phases(cym, base8 * _MULT[cym.mult] / self._rate, vib, n)
        # attenuation: modulators take their level from the high nibble, carriers from the low nibble
        r37, r38 = self._rvol[1], self._rvol[2]

        def amplitude(ch, slot, is_carrier, volume):
            env = self._envelope(ch, slot, is_carrier, n)
            att = env + volume * 3.
            return np.where(env >= _EG_MAX_DB, 0., 10. ** (-att / 20.))

        amp_hh = amplitude(7, hh, False, r37 >> 4)
        amp_sd = amplitude(7, sd, True, r37 & 15)
        amp_tom = amplitude(8, tom, False, r38 >> 4)
        amp_cym = amplitude(8, cym, True, r38 & 15)
        # the phases of hi-hat, snare and cymbal are derived from two operators and noise
        i_hh = (ph_hh * 1024.).astype(np.int64) & 1023
        i_cy = (ph_cym * 1024.).astype(np.int64) & 1023
        xor = (((i_hh >> 7) ^ (i_cy >> 5)) | ((i_cy >> 3) ^ (i_hh >> 2))) & 1
        noise = self._noise.randint(0, 2, n)
        idx_hh = (xor << 9) | np.where((xor ^ noise) == 1, 0xd0, 0x34)
        idx_sd = np.where(((i_hh >> 8) & 1) == 1, 0x200, 0x100) ^ (noise << 8)
        idx_cy = (xor << 9) | 0x100
        idx_tom = (ph_tom * 1024.).astype(np.int64) & 1023
        k = 2. * pi / 1024.
        out = (
            np.sin(idx_hh * k) * amp_hh + np.sin(idx_sd * k) * amp_sd
            + np.sin(idx_tom * k) * amp_tom + np.sin(idx_cy * k) * amp_cym
        )
        # the rhythm section is louder than the melody channels
        return 2. * out

    def _ksl_db(self, ch, slot):
        shift = _KSL_SHIFT[slot.ksl]
        if shift is None:
            return 0.
        base = _KSL_TAB[self._fnum[ch] >> 5] - 6. * (7 - self._block[ch])
        if base <= 0:
            return 0.
        return base / (2 ** shift)

    def _rhythm_active(self):
        return self._rhythm and any(
            slot.state != _SILENT
            for slot in (self._mod[7], self._car[7], self._mod[8], self._car[8])
        )

    def _is_active(self, ch):
        if self._rhythm and ch >= 7:
            # these channels' operators are used by the rhythm section
            return False
        # the output is determined by the carrier; a modulator with RR=0 never fades out by itself
        if self._car[ch].state == _SILENT:
            self._mod[ch].state = _SILENT
            self._mod[ch].att = _EG_MAX_DB
            return False
        return True

    @property
    def active(self):
        """Some channel is still sounding."""
        return any(self._car[ch].state != _SILENT for ch in range(CHANNELS)) or self._rhythm_active()

    def generate(self, n):
        """Generate n samples; return a numpy float array, one unit per channel at full level."""
        out = np.zeros(n)
        t = self._lfo_t + np.arange(n)
        vib = np.sin(2. * pi * _VIB_HZ * t / self._rate)
        am = 0.5 * (1. + np.sin(2. * pi * _AM_HZ * t / self._rate))
        self._lfo_t += n
        for ch in range(CHANNELS):
            if not self._is_active(ch):
                continue
            m, c = self._mod[ch], self._car[ch]
            fnum, block = self._fnum[ch], self._block[ch]
            base = fnum * (2 ** block) * OPLL_RATE / 2. ** 18
            # frequency in cycles per output sample
            cps_m = base * _MULT[m.mult] / self._rate
            cps_c = base * _MULT[c.mult] / self._rate
            ph_m = self._phases(m, cps_m, vib, n)
            ph_c = self._phases(c, cps_c, vib, n)
            # envelopes
            env_m = self._envelope(ch, m, False, n)
            env_c = self._envelope(ch, c, True, n)
            # static attenuations
            att_m = env_m + m.tl * 0.75 + self._ksl_db(ch, m)
            att_c = env_c + self._vol[ch] * 3. + self._ksl_db(ch, c)
            if m.am:
                att_m = att_m + am * _AM_DEPTH_DB
            if c.am:
                att_c = att_c + am * _AM_DEPTH_DB
            # a fully attenuated envelope means silence regardless of the static attenuation
            amp_m = np.where(env_m >= _EG_MAX_DB, 0., 10. ** (-att_m / 20.))
            amp_c = np.where(env_c >= _EG_MAX_DB, 0., 10. ** (-att_c / 20.))
            # modulator with feedback
            two_pi = 2. * pi
            if m.fb:
                beta = pi * 2. ** (m.fb - 6)
                y = np.empty(n)
                o1, o2 = m.out1, m.out2
                phl = (ph_m * two_pi).tolist()
                ampl = amp_m.tolist()
                half = m.wave
                res = [0.] * n
                for i in range(n):
                    s = sin(phl[i] + beta * (o1 + o2))
                    if half and s < 0.:
                        s = 0.
                    s *= ampl[i]
                    res[i] = s
                    o2 = o1
                    o1 = s
                m.out1, m.out2 = o1, o2
                mod_out = np.array(res)
            else:
                s = np.sin(ph_m * two_pi)
                if m.wave:
                    s = np.maximum(s, 0.)
                mod_out = s * amp_m
                m.out1 = float(mod_out[-1])
                m.out2 = float(mod_out[-2]) if n > 1 else 0.
            s = np.sin(ph_c * two_pi + _MOD_INDEX * mod_out)
            if c.wave:
                # half-sine: remove the DC component (mean of a half-wave is 1/pi of its amplitude)
                s = np.maximum(s, 0.) - 1. / pi
            out += s * amp_c
        if self._rhythm and self._rhythm_active():
            out += self._gen_rhythm(n, vib)
        return out


###############################################################################
# sequencer

class FMSequencer(object):
    """Plays per-channel queues of (register writes, duration) segments through an OPLL."""

    def __init__(self, sample_rate=44100):
        """Initialise."""
        self._rate = float(sample_rate)
        self.chip = OPLL(sample_rate)
        self._queues = [deque() for _ in range(CHANNELS)]
        # per channel: samples left in current segment (None if idle)
        self._left = [None] * CHANNELS
        self._carry = [0.] * CHANNELS

    @property
    def busy(self):
        """Something is queued, playing or fading out."""
        return any(self._queues) or any(l is not None for l in self._left) or self.chip.active

    def put(self, channel, writes, duration):
        """Queue a segment on a channel."""
        self._queues[channel].append((writes, duration))

    def put_batch(self, items):
        """Queue a list of (channel, writes, duration) atomically w.r.t. the caller's thread."""
        for channel, writes, duration in items:
            self._queues[channel].append((writes, duration))

    def clear(self):
        """Stop all sound."""
        for q in self._queues:
            q.clear()
        self._left = [None] * CHANNELS
        self._carry = [0.] * CHANNELS
        self.chip.reset()

    def _start_segments(self):
        for ch in range(CHANNELS):
            while self._left[ch] is None and self._queues[ch]:
                writes, duration = self._queues[ch].popleft()
                for reg, val in writes:
                    self.chip.write(reg, val)
                exact = duration * self._rate + self._carry[ch]
                samples = int(exact)
                self._carry[ch] = exact - samples
                if samples > 0:
                    self._left[ch] = samples
                # zero-length segments: apply writes and move on to the next one

    def build_chunk(self, length):
        """Generate `length` samples as signed 16-bit little-endian bytes (bytearray)."""
        out = np.zeros(length)
        pos = 0
        while pos < length:
            self._start_segments()
            active = [l for l in self._left if l is not None]
            step = min([length - pos] + active) if active else length - pos
            step = max(step, 1)
            if self.chip.active or active:
                out[pos:pos + step] = self.chip.generate(step)
            pos += step
            for ch in range(CHANNELS):
                if self._left[ch] is not None:
                    self._left[ch] -= step
                    if self._left[ch] <= 0:
                        self._left[ch] = None
        # soft clipping keeps nine loud channels from wrapping around
        scaled = 32767. * np.tanh(out * CHANNEL_PEAK / 32767.)
        return bytearray(np.rint(scaled).astype('<i2').tobytes())
