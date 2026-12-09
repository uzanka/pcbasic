"""
PC-BASIC tests.test_msxmusic
unit tests for MSX-BASIC PLAY / CALL MUSIC (MSX-MUSIC FM + PSG)

This file is released under the GNU GPL version 3 or later.
"""

import queue
import unittest

from pcbasic import Session
from pcbasic.basic.base import signals


class _Interface(object):
    """Minimal interface that collects audio events."""

    def __init__(self):
        self.audio = queue.Queue()

    def get_queues(self):
        return queue.Queue(), queue.Queue(), self.audio


def _events(program, msx=True):
    iface = _Interface()
    with Session(msx_music=msx) as s:
        s.attach(iface)
        s.execute(program)
    out = []
    while not iface.audio.empty():
        out.append(iface.audio.get())
    return out


def _fm(events):
    return [item for e in events if e.event_type == signals.AUDIO_FM for item in e.params[0]]


def _tones(events):
    return [e.params for e in events if e.event_type == signals.AUDIO_TONE]


class MSXMusicTest(unittest.TestCase):
    """MSX-MUSIC tests."""

    def test_fm_note(self):
        """A4 on FM channel 1: F-number 291 at block 3, half a second."""
        fm = _fm(_events('CALL MUSIC(0,0,1)\nPLAY #2,"@8 V15 O4 L4 A"'))
        on = [seg for seg in fm if seg[1] and seg[1][0][0] == 0x30 and seg[2] > 0][-1]
        regs = dict(on[1])
        self.assertEqual(on[0], 0)
        self.assertEqual(on[2], 0.5)
        self.assertEqual(regs[0x30], (8 << 4) | 0)
        self.assertEqual(regs[0x10] | ((regs[0x20] & 1) << 8), 291)
        self.assertEqual((regs[0x20] >> 1) & 7, 3)
        self.assertTrue(regs[0x20] & 0x10)

    def test_psg_note(self):
        """PLAY without device uses the PSG tone voices."""
        tones = _tones(_events('PLAY "O4 L4 A","O5 C"'))
        freqs = sorted(round(t[1]) for t in tones if t[1])
        self.assertEqual(freqs, [440, 523])
        self.assertEqual({t[0] for t in tones}, {0, 1})

    def test_timing(self):
        """Dots, ties, tuplets."""
        fm = _fm(_events('CALL MUSIC(0,0,1)\nPLAY #2,"T120 D4. E4&E4 {CDE}4"'))
        durations = [round(d, 4) for _, w, d in fm[10:] if d > 0 and w and w[0][0] == 0x30]
        self.assertEqual(durations, [0.75, 1.0] + [round(0.5 / 3, 4)] * 3)

    def test_string_roles(self):
        """Mode 1 with three melody strings: then the rhythm string, then three PSG strings."""
        ev = _events('CALL MUSIC(1,0,1,1,1)\nPLAY #2,"C","E","G","B","D","F","A"')
        # melody channels 1-3 and the rhythm section on channel 7 (index 6)
        self.assertEqual(sorted({c for c, _, _ in _fm(ev)[10:]}), [0, 1, 2, 6])
        self.assertEqual(sorted({t[0] for t in _tones(ev)}), [0, 1, 2])

    def test_multi_channel_string(self):
        """A string with two allocated channels alternates between them."""
        fm = _fm(_events('CALL MUSIC(0,0,2)\nPLAY #2,"CDEF"'))
        chans = [c for c, w, d in fm[10:] if w and w[0][0] >= 0x30 and w[0][0] < 0x39 and d > 0]
        self.assertEqual(chans, [0, 1, 0, 1])

    def test_errors(self):
        """Illegal values raise Illegal function call."""
        for prog in (
                'PLAY #2,"C"',
                'PLAY "O9C"',
                'PLAY "Q4C"',
                'CALL MUSIC(0,0,1):PLAY #2,"S1C"',
                'CALL MUSIC(1,0,3,3,3)',
                'PLAY "C","D","E","F"',
                'CALL MUSIC(0,0,1):PLAY #2,"C","B"',
                'CALL MUSIC(1,0,1):PLAY #2,"C","J"',
            ):
            with Session(msx_music=True) as s:
                s.attach(_Interface())
                s.execute(
                    '10 ON ERROR GOTO 90\n20 %s\n30 END\n90 E=ERR:RESUME 30\nRUN' % prog.replace('\n', ':')
                )
                self.assertEqual(s.get_variable('E!'), 5, prog)

    def test_rhythm_beats(self):
        """Rhythm string: groups of instruments play together, a number is the wait."""
        fm = _fm(_events('CALL MUSIC(1,0,1)\nPLAY #2,"C","BSH8H8S!H!8"'))
        beats = [(d, dict(w)[0x0e]) for c, w, d in fm if c == 6 and d > 0 and 0x0e in dict(w) and dict(w)[0x0e] & 0x1f]
        # BSH8 (0x19), H8 (0x01), S!H!8 (0x09), each with the rhythm enable bit 0x20
        self.assertEqual([m for _, m in beats], [0x39, 0x21, 0x29])
        self.assertEqual([round(d, 3) for d, _ in beats], [0.25] * 3)
        # accented instruments use the accent volume (@A): default is the loudest
        accent = [dict(w) for c, w, d in fm if c == 6 and d > 0 and dict(w).get(0x0e) == 0x29][0]
        self.assertEqual(accent[0x37], 0x00)

    def test_rhythm_accent_volume(self):
        """@A sets the accent volume; V the normal volume."""
        fm = _fm(_events('CALL MUSIC(1,0,1)\nPLAY #2,"C","V15 @A8 B!S4"'))
        regs = [dict(w) for c, w, d in fm if c == 6 and d > 0 and dict(w).get(0x0e) == 0x38][0]
        # bass drum accented: attenuation 15-8 = 7, snare normal: attenuation 0
        self.assertEqual(regs[0x36] & 15, 7)
        self.assertEqual(regs[0x37] & 15, 0)

    def test_gw_mode_unchanged(self):
        """Without the option, PLAY is plain GW-BASIC."""
        ev = _events('PLAY "C"', msx=False)
        self.assertEqual([e.event_type for e in ev if e.event_type == signals.AUDIO_FM], [])
        self.assertTrue(_tones(ev))


class OPLLTest(unittest.TestCase):
    """YM2413 emulation tests."""

    def test_pitch_and_silence(self):
        import numpy as np
        from pcbasic.interface import opll
        rate = 44100
        seq = opll.FMSequencer(rate)
        seq.put(0, ((0x30, 0x80), (0x10, 291 & 255), (0x20, 0x10 | (3 << 1) | 1)), 0.5)
        seq.put(0, ((0x20, (3 << 1) | 1),), 0.5)
        pcm = np.frombuffer(seq.build_chunk(rate), dtype='<i2').astype(float)
        seg = pcm[2000:20000]
        spectrum = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
        freq = np.argmax(spectrum) * rate / len(seg)
        self.assertAlmostEqual(freq, 441.5, delta=5)
        self.assertEqual(int(np.abs(pcm[-1000:]).max()), 0)
        self.assertFalse(seq.busy)

    def test_rhythm_instruments(self):
        """Each rhythm instrument sounds, fades out and has its own character."""
        import numpy as np
        from pcbasic.interface import opll
        rate = 44100
        centroids = {}
        for name, bit in (('bd', 0x10), ('sd', 0x08), ('tom', 0x04), ('cym', 0x02), ('hh', 0x01)):
            seq = opll.FMSequencer(rate)
            seq.put(0, (
                (0x16, 0x20), (0x26, 0x05), (0x17, 0x50), (0x27, 0x01), (0x18, 0xc0), (0x28, 0x01),
                (0x36, 0), (0x37, 0), (0x38, 0), (0x0e, 0x20),
            ), 0)
            seq.put(0, ((0x0e, 0x20 | bit),), 0.3)
            seq.put(0, ((0x0e, 0x20),), 0.7)
            pcm = np.frombuffer(seq.build_chunk(rate), dtype='<i2').astype(float)
            self.assertGreater(np.abs(pcm[:2000]).max(), 1000, name)
            self.assertEqual(int(np.abs(pcm[-2000:]).max()), 0, name)
            spectrum = np.abs(np.fft.rfft(pcm[:4410] * np.hanning(4410)))
            freqs = np.fft.rfftfreq(4410, 1. / rate)
            centroids[name] = (spectrum * freqs).sum() / spectrum.sum()
            for _ in range(5):
                if not seq.busy:
                    break
                seq.build_chunk(rate)
            self.assertFalse(seq.busy, name)
        self.assertLess(centroids['bd'], 1500)
        self.assertLess(centroids['tom'], 2000)
        for name in ('sd', 'cym', 'hh'):
            self.assertGreater(centroids[name], 5000, name)

    def test_rhythm_mode_switches_channels(self):
        """In rhythm mode channels 8 and 9 no longer play melodies."""
        import numpy as np
        from pcbasic.interface import opll
        seq = opll.FMSequencer(44100)
        seq.put(0, ((0x0e, 0x20), (0x37, 0x03), (0x17, 0x50), (0x27, 0x10 | 0x02 | 1)), 0.2)
        pcm = np.frombuffer(seq.build_chunk(8820), dtype='<i2')
        self.assertEqual(int(np.abs(pcm).max()), 0)


if __name__ == '__main__':
    unittest.main()
