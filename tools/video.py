#!/usr/bin/env python3
"""Render the drivingfalcon promo videos and covers from real game frames, with an original score.

Runs the game headless through tools/capture.py's helpers, scripts every scene with the game's own
APIs (spawn_traffic, hail, join, fire, barrel_roll, the lightspeed states, zen mode), paints each
frame with Pillow and pipes it to ffmpeg (libx264, CPU only). tools/score.py then writes a soundtrack
timed to what was rendered, and ffmpeg muxes it in as AAC.

    python3 tools/video.py                 # 16:9 + 9:16 videos and both covers
    python3 tools/video.py 9x16 covers     # any of: 16x9 9x16 covers
    python3 tools/video.py --out DIR       # default: ~/Movies/drivingfalcon

Requires Pillow, numpy and ffmpeg (see tools/requirements.txt). The game itself stays stdlib-only.
"""
import collections
import os
import random
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from capture import FONT_PATH, Painter, aim_at, make_game, step  # noqa: E402
import score  # noqa: E402

import drivingfalcon as df  # noqa: E402  (capture puts the repo root on sys.path)

FPS = 30
OUT_DEFAULT = os.path.expanduser("~/Movies/drivingfalcon")
CJK_FONT = "/System/Library/Fonts/Hiragino Sans GB.ttc"
TAGLINE = "Fly the Millennium Falcon through a quiet galaxy, right in your terminal."
TAGLINE_ZH = "在终端里驾驶千年隼，穿越一个安静的银河。"
BREW = "brew install Olivia295/tap/drivingfalcon"
REPO = "github.com/Olivia295/drivingfalcon"
FAN = "A non-commercial fan project"
DISCLAIMER = "Not affiliated with Lucasfilm or Disney. Star Wars names belong to Lucasfilm Ltd."
LOTHAL, CORUSCANT, TATOOINE, BESPIN, ENDOR = 8, 7, 0, 2, 3


def ease(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def font(size, bold=False):
    return ImageFont.truetype(FONT_PATH, size, index=1 if bold else 0)


# ------------------------------------------------------------------ frames → ffmpeg
class Reel:
    """Frames of one video on their way to ffmpeg, with fades and timing marks for the score."""
    HOLD = 24                                        # frames kept back so fade_out can reach them

    def __init__(self, size, path):
        self.size, self.path = size, path
        self.buf, self.sent, self.marks = collections.deque(), 0, {}
        self.fade_n = self.fade_total = 0
        self.black = Image.new("RGB", size, (0, 0, 0))
        self.proc = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
             "-s", "%dx%d" % size, "-r", str(FPS), "-i", "-",
             "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
             "-c:v", "libx264", "-preset", "slow", "-crf", "16", "-tune", "animation", "-profile:v", "high",
             "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", path],
            stdin=subprocess.PIPE)

    @property
    def t(self):
        """Time of the next frame, in seconds."""
        return (self.sent + len(self.buf)) / FPS

    def mark(self, name):
        self.marks.setdefault(name, round(self.t, 3))

    def push(self, im):
        assert im.size == self.size, im.size
        if self.fade_n:
            im = Image.blend(self.black, im, ease(1 - self.fade_n / self.fade_total))
            self.fade_n -= 1
        self.buf.append(im)
        while len(self.buf) > self.HOLD:
            self.proc.stdin.write(self.buf.popleft().tobytes())
            self.sent += 1

    def fade_in(self, sec):
        self.fade_n = self.fade_total = max(1, int(sec * FPS))

    def fade_out(self, sec):
        n = min(len(self.buf), int(sec * FPS))
        for i in range(n):
            j = len(self.buf) - n + i
            self.buf[j] = Image.blend(self.black, self.buf[j], ease(1 - (i + 1) / n))

    def close(self):
        while self.buf:
            self.proc.stdin.write(self.buf.popleft().tobytes())
            self.sent += 1
        self.proc.stdin.close()
        if self.proc.wait():
            raise SystemExit("ffmpeg failed on " + self.path)
        return self.sent / FPS


class Cam:
    """Films one running game into a Reel, one 1/30 s game step per video frame."""

    def __init__(self, reel, g, painter, narrow=False):
        self.reel, self.g, self.painter, self.narrow = reel, g, painter, narrow

    def sink(self, cv):
        if self.narrow:
            trim_keys(cv)
        self.reel.push(self.painter.paint(cv, df.FG))

    def roll(self, sec, each=None):
        for _ in range(int(round(sec * FPS))):
            if each:
                each()
            step(self.g, 1 / FPS, 1, self.sink)

    def until(self, cond, limit=12.0):
        for _ in range(int(limit * FPS)):
            if cond():
                return
            step(self.g, 1 / FPS, 1, self.sink)
        raise RuntimeError("scene timed out")

    def glide(self, target, sec, hold=0.0):
        """Move the mouse reticle from where it is onto a craft, like a hand on the mouse would."""
        g = self.g
        x0, y0 = (g.aim_x, g.aim_y) if g.mouse_active() else (int(g.cx), int(g.cy + g.H * 0.15))
        n = max(1, int(sec * FPS))
        for i in range(n + int(hold * FPS)):
            if target.bbox:
                tx, ty = mid(target)
                k = ease((i + 1) / n)
                g.aim_x, g.aim_y = int(round(x0 + (tx - x0) * k)), int(round(y0 + (ty - y0) * k))
                g.mouse_t = g.t
            step(g, 1 / FPS, 1, self.sink)

    def follow(self, target, sec):
        self.roll(sec, lambda: target.bbox and aim_at(self.g, target))


# ------------------------------------------------------------------ directing the game
def no_tty(*_):
    raise OSError


def fresh(cols, rows, seed, system, sys_t=18.0):
    """A headless game of exactly cols×rows cells, parked in a system with chance switched off."""
    real = os.get_terminal_size
    os.get_terminal_size = no_tty                    # never pick up the size of a real terminal
    try:
        _, g = make_game(cols, rows, seed)
    finally:
        os.get_terminal_size = real
    assert (g.W, g.H) == (cols, rows), (g.W, g.H)
    g.close_help()
    g.enter_system(system)
    g.sys_t = sys_t
    direct(g)
    g.log["ships"].update({k: 1 for k in df.SHIPS})  # no "new sighting" lines on the radio
    real_enter = g.enter_system

    def enter(idx, first=False):                     # arrivals after a jump stay directed too
        real_enter(idx, first)
        direct(g)
        if g.on_arrive:
            g.on_arrive(g)
    g.enter_system, g.on_arrive = enter, None
    return g


def direct(g):
    """No random traffic, chatter, autopilot takeover or jumps: every ship is placed on cue."""
    g.spawn_t = g.chat_t = 1e9
    g.last_input = 1e9
    g.jump_at = (1e9, 1e9)
    g.crafts = []


def spawn(g, kind, mode, prewarm=False, tier=None, n=None):
    """spawn_traffic until the group has the tier / size the shot needs (only cross ships have a tier yet)."""
    for _ in range(300):
        keep = len(g.crafts)
        g.spawn_traffic(prewarm=prewarm, kind=kind, mode=mode)
        new = g.crafts[keep:]
        if (tier is None or any(c.tier == tier for c in new)) and (n is None or len(new) >= n):
            return new
        del g.crafts[keep:]
    raise RuntimeError("could not spawn %s %s" % (kind, mode))


def screen(g, c):
    return g.proj(c.x / c.z, c.y / c.z)


def put(g, c, sx, sy):
    rx, ry = g.unproj(sx, sy)
    c.x, c.y = rx * c.z, ry * c.z


def place(g, group, fx, fy):
    """Move a group so its first craft sits at (fx, fy) of the screen, keeping the formation."""
    lx, ly = screen(g, group[0])
    dx, dy = fx * g.W - lx, fy * g.H - ly
    for c in group:
        sx, sy = screen(g, c)
        put(g, c, sx + dx, sy + dy)


def mid(c):
    x0, y0, x1, y1 = c.bbox
    return (x0 + x1) // 2, (y0 + y1) // 2


def on_screen(g, c):
    return c.bbox and c.bbox[2] >= 2 and c.bbox[0] < g.W - 2 and c.bbox[3] >= 1 and c.bbox[1] < g.H - 3


def wingman(g, c, side=1):
    """Hail a ship; if it is the escorting kind and doesn't volunteer, it joins anyway (the game's 70% path).
    It flies in the front slot on `side` (1 = right), out of the way of the planet."""
    g.hail(c)
    if c.mode != "escort" and g.join(c):
        g.comms.q.append((c.cs, random.choice(df.JOIN), df.FACTION_COL[c.d["faction"]]))
    if c.mode == "escort" and c.slot[1] == 0:
        c.slot, c.ex = (side, 0), side * g.W * 0.155


def lightspeed(cam, dest, hyper_len, spooled=0.0, plot=True):
    """The real jump: spool → jump → hyper → exit, with the HUD's own course line."""
    g, reel = cam.g, cam.reel
    g.mouse_t = -99.0
    g.dest = dest
    g.set_state("spool")
    g.state_t = spooled
    if plot:
        g.say("HAN: Plotting a course for %s..." % df.SYSTEMS[dest]["name"].title(), urgent=True)
    reel.mark("spool")
    cam.until(lambda: g.state == "hyper")
    reel.mark("hyper")
    g.hyper_len = hyper_len
    cam.until(lambda: g.state == "exit")
    reel.mark("exit")


def far_bodies(g, k):
    """Planets sit a little farther off (radius × k): on a narrow screen they would fill the frame."""
    for b in g.bodies:
        b["r"] *= k
        b.pop("ck", None)


def whale_pod(spots, shrink=1.0):
    """on_arrive hook: a purrgil pod (at least one close up, listed first) set at the given screen spots."""
    def arrive(g):
        g.body_g0 = 0.4
        far_bodies(g, shrink)
        pod = spawn(g, "purrgil", "cross", prewarm=True, tier="large", n=len(spots))
        pod.sort(key=lambda c: c.tier != "large")
        for c in pod[len(spots):]:
            g.crafts.remove(c)
        for c, (fx, fy) in zip(pod, spots):
            put(g, c, fx * g.W, fy * g.H)
    return arrive


def biggest(g, kind):
    seen = [c for c in g.crafts if c.kind == kind and on_screen(g, c)]
    return min(seen, key=lambda c: c.z) if seen else None


# ------------------------------------------------------------------ narrow (vertical) terminal tidy-ups
def fit_radio(g):
    """A 54-column terminal can't show long radio lines; drop those that won't fit instead of cutting them."""
    say = g.comms.say

    def fitted(items, urgent=False):
        items = [it for it in items if (len(it[1]) + 4 if it[0] == "~" else len(it[0]) + 2 + len(it[1])) <= g.W - 6]
        if items:
            say(items, urgent)
    g.comms.say = fitted


def short_subtitles():
    """Keep the HUD's system subtitle to its first phrase on a narrow screen ("Outer Rim · …" → "Outer Rim")."""
    saved = [s["sub"] for s in df.SYSTEMS]
    for s in df.SYSTEMS:
        s["sub"] = s["sub"].split(" · ")[0]
    return lambda: [s.__setitem__("sub", v) for s, v in zip(df.SYSTEMS, saved)]


def trim_keys(cv):
    """End the bottom key-hint bar after its last whole hint rather than mid-word."""
    row = cv.ch[cv.h - 1]
    if row[-1] != " ":
        cut = "".join(row).rfind("  ")
        for i in range(max(cut, 0), cv.w):
            row[i] = " "


# ------------------------------------------------------------------ end card and covers
def text_center(d, cx, y, s, f, fill):
    w = d.textlength(s, font=f)
    d.text((cx - w / 2, y), s, font=f, fill=fill)
    return w


def end_card(size, a, layout):
    """The end card text as an RGBA overlay at opacity a (0..1)."""
    W, H = size
    ov = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    al = int(255 * a)
    cx = W / 2
    tall = layout == "tall"
    y = H * (0.29 if tall else 0.25)
    ts = 124 if tall else 120
    text_center(d, cx, y, "drivingfalcon", font(ts, bold=True), df.AMBER + (al,))
    y += ts * 1.45
    tag = font(42 if tall else 34)
    lines = ["Fly the Millennium Falcon", "through a quiet galaxy,", "right in your terminal."] if tall else [TAGLINE]
    for line in lines:
        text_center(d, cx, y, line, tag, df.FG + (al,))
        y += (42 if tall else 34) * 1.45
    text_center(d, cx, y + 4, TAGLINE_ZH, ImageFont.truetype(CJK_FONT, 38 if tall else 30), (150, 156, 170, al))
    y += (38 if tall else 30) * 1.6 + (70 if tall else 48)
    bs = 35 if tall else 44
    bf = font(bs)
    cmd_w = d.textlength("$ " + BREW, font=bf)
    pad_x, pad_y = bs * 1.0, bs * 0.55
    x0 = cx - cmd_w / 2
    d.rounded_rectangle([x0 - pad_x, y - pad_y, x0 + cmd_w + pad_x, y + bs * 1.2 + pad_y], radius=bs * 0.4,
                        fill=df.HUD_BG + (int(235 * a),), outline=(70, 76, 92, al), width=2)
    d.text((x0, y), "$ ", font=bf, fill=df.GREEN + (al,))
    d.text((x0 + d.textlength("$ ", font=bf), y), BREW, font=bf, fill=df.WHITE + (al,))
    y += bs * 1.2 + pad_y + (80 if tall else 60)
    gs = 40 if tall else 40
    text_center(d, cx, y, REPO, font(gs), df.CYAN + (al,))
    y += gs * 1.5 + (70 if tall else 46)
    fs = 34 if tall else 30
    text_center(d, cx, y, FAN, font(fs), (190, 170, 225, al))
    y += fs * 1.7
    small = font(25 if tall else 22)
    parts = ["Not affiliated with Lucasfilm or Disney.", "Star Wars names belong to Lucasfilm Ltd."] if tall else [DISCLAIMER]
    for line in parts:
        text_center(d, cx, y, line, small, (110, 116, 132, al))
        y += small.size * 1.5
    return ov


def backdrop(cols, rows, seed):
    """A real, quiet starfield for the end card: no cockpit, no HUD, no planets, drifting slowly."""
    g = fresh(cols, rows, seed, BESPIN)
    g.cockpit, g.zen, g.bodies = False, True, []
    g.cruise_speed = g.speed = 2.5
    g.comms.q, g.comms.cur = [], None
    return g


def film_end_card(reel, painter, cols, rows, layout, sec):
    g = backdrop(cols, rows, 31)
    dim = Image.new("RGB", reel.size, df.BG)
    reel.mark("end")
    n = int(sec * FPS)
    frame = []
    for i in range(n):
        t = i / FPS
        step(g, 1 / FPS, 1, frame.append)
        base = Image.blend(dim, painter.paint(frame.pop(), df.FG), 0.55)
        a = ease((t - 0.5) / 1.1)
        if a > 0:
            reel.mark("chime")
            base = Image.alpha_composite(base.convert("RGBA"), end_card(reel.size, a, layout)).convert("RGB")
        reel.push(base)


def cover_text(im, title_size, lines, box):
    """Title + taglines on a soft dark panel, for the cover images."""
    W, H = im.size
    x0, y0, x1, y1 = box
    panel = Image.new("RGBA", im.size, (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    pd.rounded_rectangle(box, radius=28, fill=(4, 6, 13, 196), outline=(70, 76, 92, 200), width=2)
    out = Image.alpha_composite(im.convert("RGBA"), panel)
    d = ImageDraw.Draw(out)
    x, y = x0 + 44, y0 + 34
    d.text((x, y), "drivingfalcon", font=font(title_size, bold=True), fill=df.AMBER)
    y += title_size * 1.35
    for s, f, col in lines:
        d.text((x, y), s, font=f, fill=col)
        y += f.size * 1.5
    return out.convert("RGB")


def covers(out_dir):
    # 16:9 for Bilibili: Tatooine's twin suns, an X-wing on the wing, a Y-wing crossing
    g = fresh(160, 45, 14, TATOOINE)
    yw = spawn(g, "ywing", "cross", prewarm=True, tier="large", n=1)[:1]
    del g.crafts[1:]
    place(g, yw, 0.6, 0.47)
    spawn(g, "xwing", "overtake")
    step(g, 1.2)
    w = biggest(g, "xwing")
    wingman(g, w)
    g.crafts = [c for c in g.crafts if c is w or c.kind == "ywing"]
    step(g, 4.0)
    g.comms.q, g.comms.cur = [], None
    aim_at(g, w)
    step(g, 0.1)
    aim_at(g, w)
    im = Painter(12, 24).paint(g.draw(), df.FG)
    zh = ImageFont.truetype(CJK_FONT, 44)
    im = cover_text(im, 104, [(TAGLINE_ZH, zh, (236, 238, 244)),
                              ("Fly the Millennium Falcon, right in your terminal.", font(30), df.FG),
                              ("$ " + BREW, font(30), df.GREEN)], (60, 70, 1060, 430))
    im.save(os.path.join(out_dir, "cover-16x9.png"), optimize=True)
    print("wrote cover-16x9.png", im.size)

    # 3:4 for Xiaohongshu: the purrgil over Lothal, natively 72×48 cells at 15×30 px
    g = fresh(72, 48, 8, LOTHAL)
    far_bodies(g, 0.7)
    pod = spawn(g, "purrgil", "cross", prewarm=True, tier="large", n=3)
    pod.sort(key=lambda c: c.tier != "large")
    for c, (fx, fy) in zip(pod, [(0.72, 0.62), (0.6, 0.44), (0.82, 0.82), (0.9, 0.52)]):
        put(g, c, fx * g.W, fy * g.H)
    step(g, 3.0)
    big = biggest(g, "purrgil")
    for _ in range(12):
        aim_at(g, big)
        step(g, 0.1)
    g.hail(big)
    g.comms.q, g.comms.cur = [], None
    step(g, 0.4)
    im = Painter(15, 30).paint(g.draw(), df.FG)
    im = cover_text(im, 92, [(TAGLINE_ZH[:9], ImageFont.truetype(CJK_FONT, 50), (236, 238, 244)),
                             (TAGLINE_ZH[10:], ImageFont.truetype(CJK_FONT, 50), (236, 238, 244)),
                             ("$ " + BREW, font(25), df.GREEN)], (50, 80, 1030, 470))
    im.save(os.path.join(out_dir, "cover-3x4.png"), optimize=True)
    print("wrote cover-3x4.png", im.size)


# ------------------------------------------------------------------ video A: 16:9, 160×45 cells at 12×24 px
def landscape(tmp):
    painter = Painter(12, 24)
    reel = Reel((1920, 1080), os.path.join(tmp, "16x9-video.mp4"))

    # 1 · cold open over Tatooine: twin suns, the cockpit, the arrival banner
    g = fresh(160, 45, 6, TATOOINE, sys_t=0.0)
    g.body_g0 = 0.5
    cam = Cam(reel, g, painter)
    far = spawn(g, "transport", "cross", prewarm=True, tier="small")[:1]
    del g.crafts[1:]
    place(g, far, 0.08 if far[0].facing > 0 else 0.6, 0.38)
    reel.fade_in(1.2)
    cam.roll(7.0)

    # 2 · ships passing: a Y-wing flight crosses, X-wings overtake, hail one and it joins as a wingman
    reel.mark("traffic")
    ys = spawn(g, "ywing", "cross", tier="large", n=2)
    place(g, ys, -0.06 if ys[0].facing > 0 else 1.06, 0.44)
    cam.roll(0.6)
    spawn(g, "xwing", "overtake", n=2)
    cam.roll(1.7)
    wing = biggest(g, "xwing")
    cam.glide(wing, 0.7, hold=0.6)
    wingman(g, wing)
    cam.follow(wing, 3.0)
    g.mouse_t = g.t - 10.5                           # the hand leaves the mouse; the reticle fades out
    cam.roll(4.0)

    # 3 · a Star Destroyer crossing; a TIE closes in, takes a warning shot and flees
    reel.mark("destroyer")
    sd = spawn(g, "stard", "cross", prewarm=True, tier="large")
    place(g, sd, 0.45 if sd[0].facing < 0 else 0.22, 0.17)
    cam.roll(1.5)
    tie = spawn(g, "tie", "oncoming")[0]
    for c in g.crafts:
        if c.kind == "tie" and c is not tie:
            c.dead = True
    g.crafts = [c for c in g.crafts if not c.dead]
    tie.z, tie.vz = 1.0, 0.2 - g.closing()
    put(g, tie, g.W * 0.53, g.H * 0.5)
    cam.roll(2.6)
    cam.glide(tie, 0.6, hold=0.4)
    for _ in range(4):                               # right-click: the quad cannons
        x, y = mid(tie)
        g.fire(x, y)
        cam.follow(tie, 0.45)
        if tie.mode == "overtake":
            break
    print("  TIE hit:", tie.mode == "overtake")
    cam.roll(1.2)
    g.mouse_t = g.t - 11.0
    cam.roll(2.4)

    # 4 · a barrel roll, then the jump to lightspeed
    reel.mark("roll")
    g.mouse_t = -99.0
    g.barrel_roll()
    cam.roll(2.4)
    g.on_arrive = whale_pod([(0.6, 0.62), (0.34, 0.3), (0.82, 0.36), (0.5, 0.82)])
    lightspeed(cam, LOTHAL, 3.2)

    # 5 · Lothal: the purrgil migrate, and they sing back when hailed
    cam.roll(4.2)
    whale = biggest(g, "purrgil")
    reel.mark("whales")
    cam.glide(whale, 0.8, hold=0.5)
    g.hail(whale)
    reel.mark("song")
    cam.follow(whale, 2.6)
    g.mouse_t = g.t - 11.0
    cam.roll(1.6)
    reel.fade_out(0.5)

    # 6 · a quick cut to Coruscant's night side and its city lights
    reel.mark("coruscant")
    g = fresh(160, 45, 12, CORUSCANT, sys_t=0.6)
    g.body_g0 = 0.8
    g.body_off_x, g.body_off_y = -g.W * 0.18, -g.H * 0.12   # swing the planet in so the dark side shows
    cam = Cam(reel, g, painter)
    lane = spawn(g, "transport", "cross", prewarm=True, tier="large")[:1]
    del g.crafts[1:]
    place(g, lane, 0.13 if lane[0].facing > 0 else 0.36, 0.36)
    shuttle = spawn(g, "shuttle", "oncoming")[0]
    shuttle.z, shuttle.vz = 0.39, 0.012 - g.closing()
    put(g, shuttle, g.W * 0.22, g.H * 0.66)
    reel.fade_in(0.4)
    cam.roll(6.6)
    reel.fade_out(0.4)

    # 7 · zen mode: no HUD, she burns on her own
    reel.mark("zen")
    g = fresh(160, 45, 9, BESPIN)
    g.zen = g.autopilot = g.auto_locked = True
    g.speed, g.boost, g.boost_wait = 13.0, 9.5, 1e9
    g.say("~: zen mode · she'll cruise, burn and jump on her own · z to come back", urgent=True)
    cam = Cam(reel, g, painter)
    reel.fade_in(0.4)
    cam.roll(3.0)
    g.say("HAN: Feel that? That's the good stuff.")
    cam.roll(5.8)
    reel.fade_out(0.8)

    # 8 · end card
    film_end_card(reel, painter, 160, 45, "wide", 7.5)
    reel.fade_out(0.6)
    return reel


# ------------------------------------------------------------------ video B: 9:16, 54×48 cells at 20×40 px
def portrait(tmp):
    painter = Painter(20, 40)
    reel = Reel((1080, 1920), os.path.join(tmp, "9x16-video.mp4"))
    restore = short_subtitles()
    try:
        # pre-roll (not filmed): over Endor, an X-wing joins up beside a Mon Cal cruiser
        g = fresh(54, 48, 4, ENDOR)
        fit_radio(g)
        far_bodies(g, 0.62)
        mc = spawn(g, "moncal", "cross", prewarm=True, tier="large")
        place(g, mc, 0.42, 0.36)
        spawn(g, "xwing", "overtake")
        step(g, 1.0)
        wingman(g, biggest(g, "xwing"), side=-1)
        g.crafts = [c for c in g.crafts if c.mode == "escort" or c.kind == "moncal"]
        g.mouse_t = -99.0
        step(g, 3.2)
        g.comms.q, g.comms.cur = [], None
        cam = Cam(reel, g, painter, narrow=True)

        # hook: the first frame has a wingman; lightspeed by 1.5 s
        g.on_arrive = whale_pod([(0.5, 0.27), (0.76, 0.6), (0.72, 0.85)], shrink=0.62)
        lightspeed(cam, LOTHAL, 2.6, spooled=1.05)

        # Lothal and its whales
        cam.roll(1.0)
        g.say("HAN: Never get tired of these big guys.", urgent=True)
        cam.roll(2.6)
        whale = biggest(g, "purrgil")
        reel.mark("whales")
        cam.glide(whale, 0.7, hold=0.4)
        g.hail(whale)
        if not g.comms.busy():
            g.say("CHEWIE: Hwaaoooooo...", urgent=True)
        reel.mark("song")
        cam.follow(whale, 2.4)
        g.mouse_t = -99.0

        # zen burn, no HUD
        reel.mark("zen")
        g.zen = g.autopilot = g.auto_locked = True
        g.boost, g.boost_wait = 9.0, 1e9
        g.say("HAN: Let's open her up a little.", urgent=True)
        cam.roll(7.0)
        reel.fade_out(0.6)

        film_end_card(reel, painter, 54, 48, "tall", 6.5)
        reel.fade_out(0.6)
    finally:
        restore()
    return reel


# ------------------------------------------------------------------ soundtrack plans and muxing
def plan_16x9(m, dur):
    return dict(
        chords=[(0, "D"), (m["traffic"], "Bm"), (m["traffic"] + 6.0, "G"), (m["destroyer"], "Em"),
                (m["destroyer"] + 5.5, "Asus"), (m["hyper"], "Glyd"), (m["exit"], "D"), (m["song"], "Bm"),
                (m["coruscant"], "G"), (m["zen"], "Em"), (m["zen"] + 4.5, "Asus"), (m["end"], "D")],
        arp=[(0, 0, 0), (m["traffic"] - 0.4, 2, 0.2), (m["spool"], 0, 0), (m["exit"] + 0.8, 2, 0.18),
             (m["zen"], 4, 0.2), (m["end"] + 3.3, 0, 0)],
        spool=m["spool"], hyper=m["hyper"], exit=m["exit"],
        whales=[m["exit"] + 2.0, m["song"] + 0.3, m["song"] + 3.0], end=m["end"], chime=m["chime"])


def plan_9x16(m, dur):
    return dict(
        chords=[(0, "Asus"), (m["hyper"], "Glyd"), (m["exit"], "D"), (m["song"], "Bm"), (m["zen"], "G"),
                (m["zen"] + 3.5, "Asus"), (m["end"], "D")],
        arp=[(0, 0, 0), (m["exit"] + 0.6, 2, 0.2), (m["zen"], 4, 0.2), (m["end"] + 3.3, 0, 0)],
        spool=None, hyper=m["hyper"], exit=m["exit"],
        whales=[m["song"] + 0.2, m["song"] + 2.8], end=m["end"], chime=m["chime"])


def finish(reel, plan, out_path, tmp):
    dur = reel.close()
    wav = os.path.join(tmp, os.path.basename(out_path) + ".wav")
    score.compose(dur, plan(reel.marks, dur), wav)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", reel.path, "-i", wav, "-map", "0:v", "-map", "1:a",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest",
                    "-movflags", "+faststart", out_path], check=True)
    print("wrote %s  %.1f s  %.1f MB  marks %s" % (out_path, dur, os.path.getsize(out_path) / 1e6, reel.marks))


def main():
    args = sys.argv[1:]
    out_dir = OUT_DEFAULT
    if "--out" in args:
        i = args.index("--out")
        out_dir = os.path.expanduser(args[i + 1])
        del args[i:i + 2]
    jobs = args or ["16x9", "9x16", "covers"]
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is required")
    os.makedirs(out_dir, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="drivingfalcon-video-")
    try:
        if "16x9" in jobs:
            finish(landscape(tmp), plan_16x9, os.path.join(out_dir, "drivingfalcon-16x9.mp4"), tmp)
        if "9x16" in jobs:
            finish(portrait(tmp), plan_9x16, os.path.join(out_dir, "drivingfalcon-9x16.mp4"), tmp)
        if "covers" in jobs:
            covers(out_dir)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
