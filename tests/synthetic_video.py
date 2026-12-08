"""Temporary videos with exact decoded timestamps and exact per-frame luma for the synthetic tests.

video_exact(ticks, tick, fps, last, levels) makes an MP4 (MJPEG, every frame a flat picture) whose decoded pts are exactly the
given ticks of time base tick = 1/N, including a first pts other than 0, and whose luma (YAVG) on frame k is levels[k]
(an integer 0-255, default 16). MP4 needs strictly increasing timestamps; video_ms(ticks, levels, fps) makes an FFV1 MKV on
1 ms ticks, which also keeps equal pts. Both read the written file back and fail when the decoded pts or the last duration are not
the requested ones, so a test never judges a timeline other than the one it describes. rate_for(pts) is the stream rate of a log;
mp4_rate is the avg_frame_rate the MP4 of video_exact reports. cuts.py, flash.py and timecheck.py all read these files themselves."""
import atexit
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import shutil
import statistics
import subprocess
import tempfile

_root = Path(tempfile.mkdtemp(prefix='vb-grid-videos-'))
atexit.register(shutil.rmtree, _root, ignore_errors=True)
COMMON = [Fraction(24000, 1001), Fraction(24), Fraction(25), Fraction(30000, 1001),
          Fraction(30), Fraction(48), Fraction(50), Fraction(60000, 1001), Fraction(60)]
SIZE = 16


def rate_for(pts):
    """Frame rate of a log: slots over the time span, snapped to a common rate within 1.2%."""
    intervals = [b - a for a, b in zip(pts, pts[1:]) if b > a]
    reference = statistics.median(intervals)
    slots = sum(max(1, round(delta / reference)) for delta in intervals)
    fps = slots / (pts[-1] - pts[0])
    nearest = min(COMMON, key=lambda f: abs(float(f) - fps))
    if abs(float(nearest) - fps) / fps < .012:
        return nearest
    return Fraction(fps).limit_denominator(1000)


def exact(value):
    """A rate or tick given as a float (30000 / 1001, 1 / 600) as the fraction it stands for."""
    return Fraction(value).limit_denominator(10 ** 6) if isinstance(value, float) else Fraction(value)


def ticks_of(pts, tick):
    """Integer ticks of log times (seconds) on time base tick."""
    tick = exact(tick)
    return [round(Fraction(str(t)) / tick) for t in pts]


def _last_duration(rel, scale, fps, last):
    typical = int(statistics.median([b - a for a, b in zip(rel, rel[1:])] or [1]))
    if last is None and fps is not None:
        wanted = round(len(rel) * scale / exact(fps)) - rel[-1]
        last = wanted if 1 <= wanted <= 2 * typical else None   # a longer last frame would be a hold of its own
    return last or typical, typical


def mp4_rate(ticks, tick, fps=None, last=None):
    """The avg_frame_rate that the MP4 of video_exact(ticks, tick, fps, last) reports: frames / total duration."""
    scale = exact(tick).denominator
    rel = [t - ticks[0] for t in ticks]
    return Fraction(len(rel) * scale, rel[-1] + _last_duration(rel, scale, fps, last)[0])


def _pictures(levels, count, pix):
    """Raw flat pictures: luma levels[k] on frame k, neutral chroma (yuvj420p for MJPEG keeps the 0-255 values as they are)."""
    levels = list(levels) if levels is not None else [16] * count
    assert len(levels) == count and all(type(v) is int and 0 <= v <= 255 for v in levels), levels
    return b''.join(bytes([v]) * (SIZE * SIZE) + bytes([128]) * (SIZE * SIZE // 2) for v in levels)


def _tree(values):
    """A setts expression giving values[N] for packet N by a balanced if() tree, so a long list stays shallow."""
    def tree(lo, hi):
        if hi - lo == 1:
            return str(values[lo])
        mid = (lo + hi) // 2
        return f'if(lt(N\\,{mid})\\,{tree(lo, mid)}\\,{tree(mid, hi)})'
    return tree(0, len(values))


def decoded(path):
    """(decoded pts, last frame duration or None, time base) of V:0 of path."""
    result = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'V:0', '-show_frames', '-show_entries',
                             'frame=best_effort_timestamp,duration:stream=time_base', '-of', 'json', str(path)],
                            capture_output=True, text=True)
    data = json.loads(result.stdout)
    frames = data['frames']
    last = frames[-1].get('duration')
    return [int(f['best_effort_timestamp']) for f in frames], int(last) if last not in (None, 'N/A') else None, data['streams'][0]['time_base']


def _encode(path, args, raw):
    result = subprocess.run(['ffmpeg', '-v', 'error', '-y', *args, str(path)], input=raw, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf-8', 'replace'))


def video_exact(ticks, tick, fps=None, last=None, levels=None):
    """MP4 (MJPEG) whose decoded pts are exactly ticks on time base tick = 1/N (ticks must increase strictly) and whose frame k
    has luma levels[k]. MP4 reports avg_frame_rate = frames / total duration, so with fps the last frame lasts what makes that
    total n / fps (rounded to a tick, when that is at least one tick); otherwise it lasts `last` ticks or the median interval."""
    tick = exact(tick)
    assert tick.numerator == 1, tick
    assert all(b > a for a, b in zip(ticks, ticks[1:])), 'MP4 needs strictly increasing pts; use video_ms for equal pts'
    scale = tick.denominator
    origin = ticks[0]
    rel = [t - origin for t in ticks]
    last, typical = _last_duration(rel, scale, fps, last)
    key = hashlib.sha256(json.dumps([scale, list(ticks), last, levels]).encode()).hexdigest()[:16]
    path = _root / f'exact-{key}.mp4'
    if path.exists():
        return str(path)
    script = _root / f'exact-{key}.bsf'
    script.write_text(f'setts=ts={_tree(list(ticks))}:duration=if(eq(N\\,{len(rel) - 1})\\,{last}\\,{typical})', encoding='ascii')
    _encode(path, ['-f', 'rawvideo', '-pix_fmt', 'yuvj420p', '-s', f'{SIZE}x{SIZE}', '-r', '25', '-i', '-',
                   '-c:v', 'mjpeg', '-q:v', '1', '-enc_time_base:v', f'1/{scale}', '-/bsf:v', str(script),
                   '-video_track_timescale', str(scale)], _pictures(levels, len(rel), 'yuvj420p'))
    got, got_last, base = decoded(path)
    assert (got, got_last, base) == (list(ticks), last, f'1/{scale}'), f'video_exact wrote pts {got[:6]}... last {got_last} on {base}'
    return str(path)


def video_ms(ticks, levels=None, fps=25, last=None):
    """FFV1 MKV (1 ms ticks) with decoded pts exactly ticks (equal pts allowed) and luma levels[k] on frame k; the last frame
    lasts `last` ms (default one frame of fps, rounded)."""
    last = last if last is not None else round(1000 / exact(fps))
    key = hashlib.sha256(json.dumps([list(ticks), last, levels, str(fps)]).encode()).hexdigest()[:16]
    path = _root / f'ms-{key}.mkv'
    if path.exists():
        return str(path)
    script = _root / f'ms-{key}.bsf'
    script.write_text(f'setts=ts={_tree(list(ticks))}:duration=if(eq(N\\,{len(ticks) - 1})\\,{last}\\,{round(1000 / exact(fps))})',
                      encoding='ascii')
    fraction = exact(fps)
    _encode(path, ['-f', 'rawvideo', '-pix_fmt', 'yuv420p', '-s', f'{SIZE}x{SIZE}', '-r', f'{fraction.numerator}/{fraction.denominator}',
                   '-i', '-', '-c:v', 'ffv1', '-enc_time_base:v', '1/1000', '-/bsf:v', str(script)],
            _pictures(levels, len(ticks), 'yuv420p'))
    got, got_last, base = decoded(path)
    assert (got, got_last, base) == (list(ticks), last, '1/1000'), f'video_ms wrote pts {got[:6]}... last {got_last} on {base}'
    return str(path)
