"""The page's sound effects: SideInstaller's (SoundEffects.swift), drawn here
in code note by note as it draws them, kept as short WAV files, and played as
system sounds. So Silent Mode mutes them, like keyboard clicks, and they mix
with whatever else plays. The page asks for one at a tap (web.py's /api/sound);
Settings › Sounds turns them off.

iOS mutes system sounds in Silent Mode only while the app's audio session
follows Silent Mode. The one that keeps a-Shell running (awake.py) doesn't, nor
does a Picture in Picture's: meanwhile the ringer's state decides, as
SpringBoard posts it. One that can't be read comes back 0, so in doubt it stays
quiet."""

import array
import ctypes
import math
import os
import sys
import threading

from . import ashell, state
from .log import line as log
from .objc import ID, ObjC

RATE = 44100
FORM = 1                # of the files kept: another number has them drawn again
FOLLOWS_SILENT_MODE = ("AVAudioSessionCategoryAmbient", "AVAudioSessionCategorySoloAmbient")

# A note's overtones: [(its pitch as a multiple of the note's, level, its ring as a part of the note's)].
WOOD = [(2, .3, .6), (3, .08, .4)]
MALLET = [(2, .28, .55), (3, .1, .35), (4.2, .05, .25)]
GLASS = [(2, .22, .5), (3.01, .08, .3), (5.4, .035, .15)]
MUTED = [(2, .45, .45), (3, .12, .3)]
SOFT = [(2, .2, .5)]


def note(pitch, ring, at=0.0, to=None, glide=0.0, level=1.0, attack=.002, over=()):
    """One struck `at` s into the sound: its pitch may slide `to` another over
    `glide` s, and it falls to about a third in `ring` s."""
    return pitch, ring, at, to, glide, level, attack, over


# name: (notes, how loud its click of noise is, s, its loudest sample)
SOUNDS = {
    # A primary button: a round, soft knock.
    "press": ([note(640, .035, to=420, glide=.05, attack=.001, over=WOOD), note(1760, .018, level=.16, attack=.001)],
              .3, .18, .5),
    # Another button: a light tick.
    "tap": ([note(1900, .012, to=1450, glide=.012, attack=.0008, over=[(2, .25, .5)])], .22, .07, .32),
    # A tab, a row, a list that opens: the quietest one.
    "tick": ([note(2600, .006, to=2250, glide=.006, attack=.0005)], .12, .04, .2),
    # Turned on: two quick notes up. Turned off: the same two down.
    "rise": ([note(990, .04, over=SOFT), note(1480, .07, at=.05, over=SOFT)], 0, .26, .3),
    "fall": ([note(1480, .04, over=SOFT), note(990, .07, at=.05, over=SOFT)], 0, .26, .26),
    # A popup closed by hand: a short slide down.
    "dismiss": ([note(1150, .05, to=540, glide=.09, attack=.003, over=[(2, .15, .5)])], 0, .2, .24),
    # Something worked: four bright notes up.
    "success": ([note(p, .42 if i == 3 else .16, at=i * .075, level=.8 + i * .065, over=MALLET)
                 for i, p in enumerate((880.0, 1108.73, 1318.51, 1760.0))], 0, 1.35, .5),
    # Something went wrong: two soft notes down.
    "error": ([note(659.25, .11, to=650, glide=.1, attack=.004, over=MUTED),
               note(523.25, .2, at=.14, to=512, glide=.25, attack=.004, over=MUTED)], 0, .95, .52),
    # Something needs the user: a glassy ding.
    "attention": ([note(784, .05, level=.55, over=GLASS), note(1046.5, .34, at=.065, over=GLASS)], 0, 1.2, .45),
}


def drawn(notes, click, length, peak):
    """The samples of a sound, 16 bits each."""
    count = int(length * RATE)
    mix = [0.0] * count
    sin, exp = math.sin, math.exp
    for pitch, ring, at, to, glide, level, attack, over in notes:
        first = int(at * RATE)
        last = min(count, first + int(ring * 9 * RATE))         # past that it's below -78 dB
        slide = math.log(to / pitch) if to and glide > 0 else 0.0
        partials = [(1, 1.0, ring)] + [(ratio, part, ring * short) for ratio, part, short in over]
        phase = 0.0
        for i in range(first, last):
            t = (i - first) / RATE
            phase += 2 * math.pi * (pitch * exp(slide * min(t / glide, 1)) if slide else pitch) / RATE
            sample = 0.0
            for ratio, part, rings in partials:
                sample += part * sin(phase * ratio) * exp(-t / rings)
            mix[i] += level * (sin(math.pi / 2 * t / attack) ** 2 if t < attack else 1) * sample
    if click:
        # White noise, high-passed, gone within a few milliseconds.
        seed, before = 0x9E3779B9, 0.0
        for i in range(min(count, RATE // 100)):
            seed = (seed * 1664525 + 1013904223) & 0xFFFFFFFF
            noise = seed / 0xFFFFFFFF * 2 - 1
            mix[i] += click * (noise - before) * exp(-i / RATE / .0012)
            before = noise
    fade = min(count, int(.008 * RATE))
    for i in range(fade):
        mix[count - 1 - i] *= i / fade
    scale = peak / max(map(abs, mix))
    return [int(max(-1, min(1, m * scale)) * 32767) for m in mix]


def wav(samples):
    """A 16-bit mono WAV file."""
    data = array.array("h", samples)
    if sys.byteorder == "big":
        data.byteswap()
    data = data.tobytes()
    number = lambda n, size: n.to_bytes(size, "little")
    return (b"RIFF" + number(36 + len(data), 4) + b"WAVEfmt " + number(16, 4) + number(1, 2) + number(1, 2)
            + number(RATE, 4) + number(RATE * 2, 4) + number(2, 2) + number(16, 2) + b"data" + number(len(data), 4) + data)


def files():
    """{name: its file}, drawn the first time and kept."""
    folder = state.path("sounds-%d" % FORM)
    os.makedirs(folder, exist_ok=True)
    kept = {}
    for name, sound in SOUNDS.items():
        kept[name] = os.path.join(folder, name + ".wav")
        if not os.path.exists(kept[name]):
            state.write_private(kept[name], wav(drawn(*sound)))
    return kept


class Player:
    """The sounds, registered with iOS."""

    def __init__(self):
        self.o = ObjC("AVFoundation", "AudioToolbox")
        self.box = ctypes.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")
        self.box.AudioServicesCreateSystemSoundID.argtypes = [ID, ctypes.POINTER(ctypes.c_uint32)]
        self.box.AudioServicesPlaySystemSound.argtypes = [ctypes.c_uint32]
        self.box.AudioServicesPlaySystemSound.restype = None
        self.libc, self.ringer = ctypes.CDLL(None), None
        self.ids = {}
        pool = self.o.pool()
        try:
            for name, path in files().items():
                url = self.o.call(ID, self.o.cls("NSURL"), "fileURLWithPath:", (ID, self.o.string(path)))
                number = ctypes.c_uint32()
                if self.box.AudioServicesCreateSystemSoundID(url, ctypes.byref(number)) == 0:
                    self.ids[name] = number.value
        finally:
            self.o.drain(pool)

    def allowed(self):
        """Whether Silent Mode lets a sound play."""
        pool = self.o.pool()
        try:
            session = self.o.call(ID, self.o.cls("AVAudioSession"), "sharedInstance")
            if self.o.text(self.o.call(ID, session, "category")) in FOLLOWS_SILENT_MODE:
                return True             # iOS sees to it
        finally:
            self.o.drain(pool)
        if self.ringer is None:
            token = ctypes.c_int()
            if self.libc.notify_register_check(b"com.apple.springboard.ringerstate", ctypes.byref(token)) != 0:
                return False
            self.ringer = token
        rings = ctypes.c_uint64()
        return self.libc.notify_get_state(self.ringer, ctypes.byref(rings)) == 0 and rings.value != 0

    def play(self, name):
        if name in self.ids and self.allowed():
            self.box.AudioServicesPlaySystemSound(self.ids[name])


_player = None
_lock = threading.Lock()


def prepare():
    """Has them ready for the first tap: drawing them takes a second or two,
    once. Only in a-Shell."""
    if ashell.is_ashell():
        threading.Thread(target=_prepare, daemon=True, name="sounds").start()


def _prepare():
    global _player
    try:
        _player = Player()
    except Exception as e:
        log("sounds: none (%s)" % e)


def play(name):
    if _player is None or not state.settings()["sounds"]:
        return
    try:
        with _lock:
            _player.play(name)
    except Exception as e:
        log("sounds: %s not played (%s)" % (name, e))
