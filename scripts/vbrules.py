"""Display-order video and text-log rules shared by the analysis commands."""
import json
import math
from decimal import Decimal, InvalidOperation
import os
import re
import subprocess
import sys
import tempfile
from threading import Lock
from fractions import Fraction
from itertools import groupby
from pathlib import Path
from typing import NamedTuple


TIME_TOL = Fraction(1, 2000)
FLAT_SD = 0.5


class VideoError(ValueError):
    pass


class VideoReadError(VideoError):
    pass


class NoFramesError(VideoReadError):
    """The picture track decodes to no display frame."""


class DisplayFrames(NamedTuple):
    fps: Fraction
    time_base: Fraction
    timestamps: tuple
    last_duration: int = None   # display duration of the last frame in time-base ticks; None when the decoder does not report it
    r_rate: Fraction = None     # stream r_frame_rate and avg_frame_rate (None when not read): their difference is a timeline_verdict reason
    avg_rate: Fraction = None

    @property
    def count(self):
        return len(self.timestamps)

    @property
    def end(self):
        return self.count / self.fps

    @property
    def origin(self):
        return self.timestamps[0] * self.time_base


def rational(value):
    return value if isinstance(value, Fraction) else Fraction(str(value))


def rate(value):
    try:
        result = rational(value)
        return result if result > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def same_file(left, right):
    """Match an output name to an input, including symlinks and hard links."""
    if os.path.normcase(os.path.realpath(left)) == os.path.normcase(os.path.realpath(right)):
        return True
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def check_output_paths(outputs, inputs):
    for output in outputs:
        for source in inputs:
            if same_file(output, source):
                raise VideoError(f'output must not be the same file as an input: {source}')


# Fill audio PTS gaps and trim overlaps beyond container timestamp rounding.
AUDIO_TIMELINE_FILTER = 'aresample=async=1:min_hard_comp=0.002:first_pts=0'


def ffprobe(path, *args):
    try:
        result = subprocess.run(['ffprobe', '-v', 'error', *args, '-of', 'json', '-i', path],
                                capture_output=True, text=True, encoding='utf-8', errors='replace')
        if result.returncode or result.stderr.strip():
            raise VideoReadError(f'ffprobe could not read {path}: {result.stderr.strip()[:300]}')
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            raise VideoReadError(f'ffprobe returned no metadata for {path}')
        return data
    except (OSError, json.JSONDecodeError) as exc:
        raise VideoReadError(f'ffprobe could not read {path}: {exc}') from exc


def track_info(path):
    data = ffprobe(path, '-show_entries',
                   'format=start_time:stream=index,codec_type,width,height,r_frame_rate,avg_frame_rate,time_base,'
                   'pix_fmt,color_range,color_space,color_transfer,color_primaries,bits_per_raw_sample'
                   ':stream_disposition=attached_pic')
    streams = data.get('streams', [])
    videos = [s for s in streams if s.get('codec_type') == 'video']
    pictures = [s for s in videos if not (s.get('disposition') or {}).get('attached_pic')]
    sounds = [s for s in streams if s.get('codec_type') == 'audio']
    picture = pictures[0] if pictures else None
    audio = sounds[0] if sounds else None
    why = []
    if len(pictures) > 1:
        why.append(f'{len(pictures)} moving-picture tracks (' +
                   ', '.join(f'#{s["index"]} {s.get("width")}x{s.get("height")}' for s in pictures) + ')')
    if picture and videos[0] is not picture:
        why.append(f'cover art (stream #{videos[0]["index"]}) comes before the picture track #{picture["index"]}')
    if len(sounds) > 1:
        why.append(f'{len(sounds)} audio tracks (' + ', '.join(f'#{s["index"]}' for s in sounds) + ')')
    return dict(picture=picture, audio=audio, tracks=why, pictures=len(pictures), sounds=len(sounds),
                f0=start_time(data.get('format')) or Fraction(0))


def start_time(stream):
    value = (stream or {}).get('start_time')
    return rational(value) if value not in (None, 'N/A') else None


def first_audio_start(path):
    """Time (seconds, Fraction) of the first decoded a:0 sample, or None when it cannot be read.

    Whether a track exists comes from the track count in track_info. The start is the integer timestamp of the first
    audio frame with samples that the decoder outputs, times the stream time base: the same decoded basis as the
    picture start. The decoder has already dropped encoder priming (AAC in MP4, Opus pre-skip), so neither a packet
    time nor a container start_time (missing in MKV, or 0 when no audio packet lies inside the probe window) is used.
    The track is decoded from its start until that frame, however many packets the dropped priming takes (a long
    Opus pre-skip in small packets spans more than 50), and the decoder is stopped there.
    """
    try:
        tick = rate(((ffprobe(path, '-select_streams', 'a:0', '-show_entries', 'stream=time_base').get('streams') or [{}])[0])
                    .get('time_base'))
    except VideoError:
        return None
    if tick is None:
        return None
    cmd = ['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries', 'frame=best_effort_timestamp,nb_samples',
           '-of', 'compact=p=0:nk=0', path]
    try:
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                              errors='replace') as process:
            try:
                for line in process.stdout:
                    fields = dict(part.split('=', 1) for part in line.strip().split('|') if '=' in part)
                    try:
                        if int(fields.get('nb_samples', 0)) <= 0:
                            continue
                        # The first frame with samples is the start; without a timestamp the start is unknown.
                        return int(fields['best_effort_timestamp']) * tick
                    except (KeyError, ValueError):
                        return None
            finally:
                process.kill()
    except OSError:
        return None
    return None


def probe_display_frames(path, picture=None):
    """Read V:0 in decoder output order, including frames emitted at EOF."""
    if picture is None:
        picture = track_info(path)['picture']
    if picture is None:
        raise VideoError(f'no moving-picture track in {path}')
    timing = _display_timing(path, picture)
    data = ffprobe(path, '-select_streams', 'V:0', '-show_frames', '-show_entries',
                   'frame=best_effort_timestamp,duration')
    return _display_from_frames(path, picture, data.get('frames'), timing)


def _display_timing(path, picture):
    fps = rate(picture.get('avg_frame_rate')) or rate(picture.get('r_frame_rate'))
    tick = rate(picture.get('time_base'))
    if fps is None or tick is None:
        raise VideoError(f'could not read the picture rate or time base of {path}')
    return fps, tick


def _display_from_frames(path, picture, frames, timing):
    """Build the shared display timeline from decoded ffprobe frame rows."""
    fps, tick = timing
    if not frames:
        raise NoFramesError(f'could not decode any display frames of {path}')
    try:
        timestamps = tuple(int(frame['best_effort_timestamp']) for frame in frames)
    except (KeyError, TypeError, ValueError) as exc:
        raise VideoError(f'could not read all decoded picture timestamps of {path}: {exc}') from exc
    if any(b < a for a, b in zip(timestamps, timestamps[1:])):
        raise VideoError(f'could not verify display order of {path}: decoded timestamps go backwards')
    # The last frame has no following timestamp, so its hold is read from its decoded duration.
    try:
        last_duration = int(frames[-1]['duration'])
    except (KeyError, TypeError, ValueError):
        last_duration = None
    return DisplayFrames(fps, tick, timestamps, last_duration if last_duration and last_duration > 0 else None,
                         rate(picture.get('r_frame_rate')), rate(picture.get('avg_frame_rate')))


def _period_ticks(display):
    """The frame period 1 / fps in time-base ticks, as (numerator, denominator)."""
    period = 1 / (display.fps * display.time_base)
    return period.numerator, period.denominator


def validate_timeline(display):
    """Return the first frame whose decoded timestamp differs by over one frame (the timeline check of require_video)."""
    # Compare in integer units (ticks x period denominator) so a departure of exactly one frame is allowed.
    num, den = _period_ticks(display)
    first = display.timestamps[0]
    return next((i for i, pts in enumerate(display.timestamps)
                 if abs((pts - first) * den - i * num) > num), None)


RATE_TOLERANCE = Fraction(5, 1000)


def rate_why(display):
    """The stream metadata reason of timeline_verdict: avg_frame_rate and r_frame_rate differ by more than 0.5%."""
    r, avg = display.r_rate, display.avg_rate
    if r and avg and abs(avg / r - 1) > RATE_TOLERANCE:
        return [f'VFR: avg_frame_rate {float(avg):.3f} and r_frame_rate {float(r):.3f} differ']
    return []


class TimelineVerdict(NamedTuple):
    status: str      # 'pass', 'stop' or 'undecided'
    reasons: tuple   # each starting with "VFR: "; empty when the timeline passes


def timeline_verdict(display):
    """Whether the decoded display timeline may be analysed on the nominal time axis n / fps: 'pass', 'stop' or 'undecided',
    with the reasons. timecheck.py, cuts.py and flash.py all take their timeline verdict from this one function.

    fps is the stream frame rate (avg_frame_rate), T = 1 / fps, and times count from the first displayed frame. It passes when
    avg_frame_rate and r_frame_rate are within 0.5% of each other (rate_why), every pts is within one
    frame of n x T; the reported display end (the last pts plus the decoded duration of the last frame) is within one frame of
    N x T; and every display length (the pts interval to the next frame, and the reported last duration) is at least T / 2 and at
    most 2T. Every limit itself passes, and the comparisons are exact fractions of the integer pts and the time base. A single frame
    with no reported duration can pass on the rates alone. With two or more frames and no reported last duration, the end cannot be checked:
    the verdict is 'undecided' when nothing else fails, and 'stop' with that reason added when something else does.
    The verdict is about the frame times of this file, not about how it was made: frames dropped from a faster source pass when
    every display still keeps within these limits, as the same frames written at the lower rate would."""
    why = rate_why(display)
    ts = display.timestamps
    if not ts or (len(ts) == 1 and display.last_duration is None):
        return TimelineVerdict('stop' if why else 'pass', tuple(why))
    fps, period = display.fps, 1 / display.fps
    times = [(t - ts[0]) * display.time_base for t in ts]
    frame_ms = float(1000 * period)

    def ms(value):
        return float(1000 * value)
    off = next((n for n, t in enumerate(times) if abs(t - n * period) > period), None)
    if off is not None:
        why.append(f'VFR: frame {off} is {ms(times[off]):.1f}ms after the first frame, more than 1 frame off its nominal time '
                   f'{ms(off * period):.1f}ms ({float(fps):.3f}fps)')
    lengths = [b - a for a, b in zip(times, times[1:])]
    same = next((k for k, d in enumerate(lengths) if d == 0), None)
    if same is not None:
        why.append(f'VFR: frames {same} and {same + 1} have the same pts (a 0 ms interval)')
    short = next((k for k, d in enumerate(lengths) if 0 < d and 2 * d < period), None)
    if short is not None:
        why.append(f'VFR: the pts interval before frame {short + 1} is {ms(lengths[short]):.1f}ms, below 0.5x the frame interval '
                   f'{frame_ms:.1f}ms')
    long = next((k for k, d in enumerate(lengths) if d > 2 * period), None)
    if long is not None:
        why.append(f'VFR: the pts interval before frame {long + 1} is {ms(lengths[long]):.1f}ms, more than 2x the frame interval '
                   f'{frame_ms:.1f}ms (long hold)')
    if display.last_duration is None:
        if why:
            why.append('VFR: the decoder does not report how long the last picture is shown, so the display end and the last display '
                       'length are not checked')
            return TimelineVerdict('stop', tuple(why))
        return TimelineVerdict('undecided', ('VFR: the decoder does not report how long the last picture is shown, so the display end '
                                             'cannot be checked and the timeline cannot be judged',))
    last = display.last_duration * display.time_base
    if last > 2 * period:
        why.append(f'VFR: the last picture is shown for {ms(last):.1f}ms, more than 2x the frame interval {frame_ms:.1f}ms '
                   '(long hold at the end)')
    elif 2 * last < period:
        why.append(f'VFR: the last picture is shown for {ms(last):.1f}ms, below 0.5x the frame interval {frame_ms:.1f}ms')
    end, nominal = times[-1] + last, len(ts) * period
    if abs(end - nominal) > period:
        why.append(f'VFR: the display ends {ms(end):.1f}ms after the first frame (last pts plus its duration), more than 1 frame off '
                   f'{len(ts)} frames / fps = {ms(nominal):.1f}ms')
    return TimelineVerdict('stop' if why else 'pass', tuple(why))


def _open_display(path, *, candidate=False, empty_exit=None):
    """Track layout, decoded display frames and start offset of V:0 of path, as every video reader checks them before its timeline."""
    try:
        info = track_info(path)
        if candidate and not info['tracks'] and info['picture'] is None:
            raise VideoReadError('no moving-picture track')
        if info['tracks'] or info['picture'] is None:
            reasons = info['tracks'] + ([] if info['picture'] else ['no moving-picture track (cover art only, or no video at all)'])
            advice = ('Select a source with a moving-picture track.' if info['picture'] is None else
                      'Use timecheck.py <original> --fix <new-output.mkv> to keep V:0 and a:0.')
            sys.exit(f'STOP: TRACKS: {path}: ' + '; '.join(reasons) + '. ' + advice)
        display = probe_display_frames(path, info['picture'])
    except VideoError as exc:
        if candidate and isinstance(exc, VideoReadError):
            print(f'skipped {path}: {exc}')
            return None
        if empty_exit is not None and isinstance(exc, NoFramesError):
            print(f'STOP: {exc}', file=sys.stderr)
            raise SystemExit(empty_exit)
        sys.exit(f'STOP: {exc}')
    offset = display.origin - info['f0']
    if abs(offset) > 1 / display.fps:
        sys.exit(f'STOP: the picture of {path} starts {float(offset):+.3f}s relative to the file start. '
                 'Make a zero-start copy with timecheck.py <original> --fix <new-output.mkv>.')
    return display


def analysis_display(path, command):
    """The decoded display frames of V:0 of path for cuts.py and flash.py (command names the caller in the advice), judged by
    timeline_verdict before anything is measured or printed. A track or start offset reason, or a timeline that does not pass,
    stops with STOP and exit 1, as require_video does; a picture track with no decoded frame stops with exit 2, like an empty
    measurement."""
    display = _open_display(path, empty_exit=2)
    verdict = timeline_verdict(display)
    if verdict.status != 'pass':
        sys.exit('STOP: ' + '; '.join(w.removeprefix('VFR: ') for w in verdict.reasons) + f' ({path}). '
                 f'Make a constant-frame-rate copy with timecheck.py <original> --fix <new-output.mkv> '
                 f'and run {command} on it (SKILL.md step 3)')
    return display


def require_video(path, *, candidate=False):
    display = _open_display(path, candidate=candidate)
    if display is None:
        return None
    bad = validate_timeline(display)
    if bad is not None:
        elapsed = (display.timestamps[bad] - display.timestamps[0]) * display.time_base
        sys.exit(f'STOP: {path} frame {bad} pts {float(elapsed):.3f}s is off from frame index / fps '
                 f'{float(bad / display.fps):.3f}s by more than 1 frame. '
                 'Make a constant-frame-rate copy with timecheck.py <original> --fix <new-output.mkv>.')
    return display


def ensure_frame_count(path, actual, expected):
    if actual != expected:
        sys.exit(f'STOP: {path}: decoded {actual} frames, expected {expected} display frames.')


def frame_at(t, fps, exact=False):
    """Index of the frame shown at t. Allow 0.5 ms for a written timestamp."""
    position = rational(t) * rational(fps)
    return math.floor(position + (0 if exact else TIME_TOL * rational(fps)))


def frame_from(t, fps, exact=False):
    """Index of the first frame starting on or after t."""
    position = rational(t) * rational(fps)
    return math.ceil(position - (0 if exact else TIME_TOL * rational(fps)))


def frame_range(start, end, fps, count):
    """Inclusive time endpoints, clipped to the display frames."""
    return range(max(0, frame_at(start, fps)), min(count, frame_at(end, fps) + 1))


def _picture_read_error(message, candidate):
    if candidate:
        raise VideoReadError(message)
    sys.exit(f'STOP: {message}')


def read_pictures(path, indices, *, candidate=False):
    """Read exact display indices in ascending order without seeking by timestamp."""
    import cv2
    if not indices:
        return
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        _picture_read_error(f'could not open {path}. Check that the path is ASCII and the codec is supported.', candidate)
    try:
        current = -1
        for index in indices:
            while current < index:
                current += 1
                if not cap.grab():
                    _picture_read_error(f'could not decode {path} frame {current}', candidate)
            ok, picture = cap.retrieve()
            if not ok:
                _picture_read_error(f'could not read {path} frame {index}', candidate)
            yield index, picture
    finally:
        cap.release()


def read_picture_range(path, start, end):
    display = require_video(path)
    indices = frame_range(start, end, display.fps, display.count)
    return [(float(i / display.fps), picture) for i, picture in read_pictures(path, indices)]


def sample_plan(fps, count, step, start=None, end=None, *, unique=False):
    """Pairs of nominal sample times and the display indices visible at those times."""
    interval = rational(step)
    if interval <= 0:
        raise ValueError('sample interval must be positive')
    fps = rational(fps)
    t = Fraction(0) if start is None else rational(start)
    end = None if end is None else rational(end)
    limit = count / fps
    plan = []
    n = frame_at(t, fps, exact=start is None)
    while t < limit and (end is None or t <= end):
        if 0 <= n < count and (not unique or not plan or n != plan[-1][1]):
            plan.append((t, n))
        t += interval
        n = frame_at(t, fps, exact=True)
    return plan


def read_optional_bytes(path):
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return None


def check_cut_snapshot(path, original):
    try:
        current = read_optional_bytes(path)
    except OSError as exc:
        raise VideoError(f'could not read {path}: {exc}. Release its lock or use a separate work folder.') from exc
    if current != original:
        raise VideoError(f'{path} changed during analysis. The current file was preserved; '
                         'finish editing and rerun, or use a separate work folder.')


def publish_cut_list(staged, target, original):
    check_cut_snapshot(target, original)
    os.replace(staged, target)


def cut_frames(data, key, *, optional=False):
    """Read a producer cut key, rejecting seconds-only lists at the CLI boundary."""
    by_key = data.get('_frames') if isinstance(data, dict) else None
    if isinstance(by_key, dict):
        if key not in by_key and key not in data:
            if optional:
                return []
            print(f'key {key!r} not found in cuts.json. Available keys: {list(by_key)}', file=sys.stderr)
            raise SystemExit(2)
        frames = by_key.get(key)
        if isinstance(frames, list) and all(type(n) is int for n in frames):
            return frames
    print(f"ERROR: cuts.json needs integer display frame numbers in _frames[{key!r}]. "
          "Regenerate the cuts with cuts.py and rerun darktrans.py if needed.", file=sys.stderr)
    raise SystemExit(2)


def cut_boundaries(frames, fps, count, duration=None):
    """Return (frame index, start time) for distinct interior cut frames."""
    limit = count / fps if duration is None else min(count / fps, duration)
    return [(n, n / fps) for n in sorted(set(frames)) if 0 < n < count and n / fps < limit]


SHOT_MARGIN = Fraction(1, 20)


def shot_differences(values, fps, start, stop):
    """Return consecutive in-shot differences, or None when coverage is incomplete."""
    first = math.floor((start + SHOT_MARGIN) * fps) + 1
    end = math.ceil((stop - SHOT_MARGIN) * fps)
    if end <= first:
        return values[:0]
    if end > len(values) + 1:   # the difference into frame 1 is the first row
        return None
    return values[first - 1:end - 1]


def span_end(ts, index, step):
    return ts[index + 1] if index + 1 < len(ts) else ts[index] + step


def log_time(text, path):
    """Return a metadata=print pts_time value. Exit 2 with STOP for a negative or non-numeric time."""
    # Log readers place samples on a time axis that starts at 0, so a frame before 0 or without a time
    # (NOPTS, N/A) cannot be placed. Ordinary FFmpeg extraction commands do not write such frames.
    try:
        value = Fraction(text) if text else None
    except (ValueError, ZeroDivisionError):
        value = None
    if value is None or value < 0:
        print(f'STOP: {path} has a frame with pts_time:{text}{"" if text else " (empty or absent)"}. '
              'Logs with negative or missing frame times are not supported. '
              'Extract the log again from the source with its original timestamps (no setpts shift).', file=sys.stderr)
        raise SystemExit(2)
    return value


# metadata=print writes each frame as a header line "frame:N pts:P pts_time:T" followed by key=value lines.
# A metadata value may itself contain "pts:" or "pts_time:" text, so frame times are read from the header line only.
# The optional [...] prefix is the log prefix FFmpeg adds when the print goes to its log instead of file=.
_FRAME_HEADER = re.compile(r'(?:\[[^\]]*\]\s*)?frame:\s*(\d+)(?:\s|$)')
_HEADER_FIELD = {name: re.compile(rf'(?:^|\s){name}:[ \t]*(\S*)') for name in ('pts', 'pts_time')}


def frame_header(line, path, *, read_time=True):
    """Return (frame number, pts text, pts_time) for a metadata=print frame header line, or None for any other line.
    With read_time, an empty, absent, negative or non-numeric pts_time on the header exits 2 (log_time);
    without it, the time is None and not checked."""
    match = _FRAME_HEADER.match(line)
    if not match:
        return None
    rest = line[match.end(1):]
    pts = _HEADER_FIELD['pts'].search(rest)
    time = None
    if read_time:
        found = _HEADER_FIELD['pts_time'].search(rest)
        time = log_time(found[1] if found else '', path)
    return int(match[1]), pts[1] if pts else None, time


def metadata_log(path, key, *, read_time=True):
    """Read FFmpeg metadata values with their frame numbers and optional decimal times.
    Frame numbers and times come from the frame header lines only (frame_header).
    With read_time, an empty, absent, negative or non-numeric pts_time exits 2 (log_time). Without it, times are not read."""
    header = None
    values = []
    with open(path, encoding='utf-8', errors='ignore') as file:
        for line in file:
            found = frame_header(line, path, read_time=read_time)
            if found:
                header = found[0], found[2]
            elif header is not None and line.startswith(key + '='):
                value = Decimal(line.split('=', 1)[1]) if key == YAVG_KEY else float(line.split('=', 1)[1])
                if not math.isfinite(value):
                    raise VideoError(f'{path} has a non-finite {key} value on frame {header[0]}.')
                values.append((*header, value))
                header = None
    if any(n != expected for expected, (n, _, _) in enumerate(values)):
        raise VideoError(f'{path} has missing or out-of-order frame values. Extract the full per-frame log again.')
    return values


def framediff_grid(times, metadata, frames=None, *, require_metadata=False):
    """Read motion's grid or verify a legacy CSV's consecutive frame times."""
    fps = rate(metadata.get('fps_fraction'))
    count = metadata.get('display_frames')
    if frames is not None and frames != list(range(1, len(times) + 1)):
        raise VideoError('framediff.csv frame numbers are not consecutive. Rerun motion.py.')
    if fps and type(count) is int and count > 0:
        if len(times) >= count or any(
                abs(rational(t) - n / fps) > min(TIME_TOL, 1 / (4 * fps))
                for n, t in enumerate(times, 1)):
            raise VideoError('framediff.csv is inconsistent with motion_meta.json. Rerun motion.py.')
        if len(times) + 1 < count:
            print(f'framediff.csv is missing {count - len(times) - 1} trailing differences. '
                  'Using the display end from motion_meta.json.', file=sys.stderr)
        return fps, count
    if require_metadata:
        raise VideoError('motion_meta.json needs a video-derived fps and display count. Rerun motion.py on the source video.')
    if len(times) == 0:
        raise VideoError('framediff.csv has no frame times and motion_meta.json has no display grid')
    starts = [rational(t) for t in times]
    period = (starts[-1] / len(starts)).limit_denominator(1000000)
    if period <= 0 or any(abs(t - n * period) > min(TIME_TOL, period / 4)
                          for n, t in enumerate(starts, 1)):
        raise VideoError('framediff.csv times do not form a consecutive display grid. Rerun motion.py.')
    return 1 / period, len(starts) + 1


def read_framediff(path, meta_path, *, require_metadata=False, include_rate_source=False):
    """Read frame differences in display order and recover their nominal grid."""
    import csv
    with Path(path).open(newline='') as file:
        reader = csv.DictReader(file)
        rows = list(reader)
        frames = [int(row['frame']) for row in rows] if 'frame' in (reader.fieldnames or ()) else None
    meta_path = Path(meta_path)
    metadata = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    fps, count = framediff_grid([row['t'] for row in rows], metadata, frames,
                                require_metadata=require_metadata)
    result = ([(float(n / fps), float(row['mad'])) for n, row in enumerate(rows, 1)], fps, count)
    if include_rate_source:
        stored_rate = rate(metadata.get('fps_fraction'))
        stored_count = metadata.get('display_frames')
        return (*result, stored_rate is not None and type(stored_count) is int and stored_count > 0)
    return result


def mask_sample_indices(count, samples):
    import numpy as np
    return set(np.linspace(int(count * 0.03), min(count - 1, max(int(count * 0.97), 1)),
                           samples).astype(int))


def _select_expression(indices):
    # Contiguous runs need only one comparison. A balanced decision tree bounds
    # evaluation depth even when there are many non-contiguous samples.
    runs = []
    for _, group in groupby(enumerate(indices), lambda pair: pair[1] - pair[0]):
        consecutive = [n for _, n in group]
        runs.append((consecutive[0], consecutive[-1]))

    def branch(start, end):
        if end - start == 1:
            lo, hi = runs[start]
            return f'eq(n,{lo})' if lo == hi else f'between(n,{lo},{hi})'
        middle = (start + end) // 2
        return f'if(lt(n,{runs[middle][0]}),{branch(start, middle)},{branch(middle, end)})'

    return branch(0, len(runs))


def iter_selected(path, ordered, filters, width, height, pixel_format='gray', *, candidate=False):
    """Yield the selected display frames and verify the count and decoder exit."""
    import numpy as np
    shape = (height, width) if pixel_format == 'gray' else (height, width, 3)
    size = math.prod(shape)
    vf = f"select='{_select_expression(ordered)}',{filters},format={pixel_format}"
    try:
        with tempfile.TemporaryDirectory(prefix='vb_select_') as directory, tempfile.TemporaryFile() as error:
            script = Path(directory) / 'filter.txt'
            script.write_text(vf, encoding='ascii')
            cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-xerror',
                   '-i', path, '-map', '0:V:0', '-an',
                   '-/vf', str(script), '-fps_mode', 'passthrough', '-f', 'rawvideo', '-']
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=error) as process:
                actual = 0
                while len(buf := process.stdout.read(size)) == size:
                    actual += 1
                    yield np.frombuffer(buf, np.uint8).reshape(shape)
                status = process.wait()
            if status or actual != len(ordered) or buf:
                error.seek(0)
                message = error.read(300).decode('utf-8', 'replace').strip()
                _picture_read_error(f'{path}: decoded {actual} samples, expected {len(ordered)}. {message}', candidate)
    except OSError as exc:
        _picture_read_error(f'could not decode samples of {path}: {exc}', candidate)


def decode_selected(path, indices, filters, width, height, pixel_format='gray', *, candidate=False):
    """Return the verified pictures in sample order, restoring repeated indices."""
    import numpy as np
    ordered = sorted(set(indices))
    pictures = np.stack(list(iter_selected(path, ordered, filters, width, height, pixel_format, candidate=candidate)))
    return pictures if ordered == indices else pictures[np.searchsorted(ordered, indices)]


def onset_peaks(envelope):
    scores = (envelope - envelope.mean()) / (envelope.std() + 1e-9)
    return [i for i in range(3, len(envelope) - 3)
            if scores[i] > 0.5 and envelope[i] == envelope[i - 3:i + 4].max()]


def onset_period(envelope, sr, hop):
    import numpy as np
    if len(onset_peaks(envelope)) < 2:
        return None, None
    centered = envelope - envelope.mean()
    ac = np.correlate(centered, centered, 'full')[len(centered) - 1:]
    lags = np.arange(len(ac)) * hop / sr
    eligible = (lags > 0.3) & (lags < 1.0) & (ac > 0)
    if not eligible.any():
        return None, None
    # Prefer tempos near 120 BPM mildly to reduce octave errors.
    bpm = 60 / lags[eligible]
    scores = ac[eligible] * np.exp(-0.5 * np.log2(bpm / 120) ** 2)
    j = np.flatnonzero(eligible)[np.argmax(scores)]
    return lags[j], ac[j] / ac[0]


def picture_vector_or_none(picture, *, minimum_sd=FLAT_SD, strict=False):
    """Return a unit-length picture vector when population SD meets the floor."""
    import numpy as np
    vector = np.asarray(picture, dtype=np.float64).ravel()
    if not vector.size or not np.isfinite(vector).all():
        return None
    centered = vector - vector.mean()
    variance = np.mean(centered * centered)
    sd = math.sqrt(variance)
    if not math.isfinite(sd) or sd < max(FLAT_SD, minimum_sd) or (strict and sd == minimum_sd):
        return None
    return (centered / math.sqrt(variance * vector.size)).astype(np.float32)


def correlation_at_least(value, threshold):
    """Compare the unrounded correlation to the candidate threshold."""
    return float(value) >= threshold


SCENE_KEY = 'lavfi.scene_score'
YAVG_KEY = 'lavfi.signalstats.YAVG'
# The per-frame measurements of reference.md "Cuts and black frames": the scene score of select, and the luma plane brought to
# 8 bits (extractplanes=y,format=gray) for signalstats. Each chain negotiates its pixel format on its own, as the two separate
# commands do. {rgb} is empty, or format=yuv444p for video stored as RGB.
_SCENE_CHAIN = f"select='gte(scene,0)',metadata=print:key={SCENE_KEY}:file=scene.txt"
_YAVG_CHAIN = f'{{rgb}}extractplanes=y,format=gray,signalstats,metadata=print:key={YAVG_KEY}:file=yavg.txt'
_RGB = 'format=yuv444p,'
_NO_LUMA = 'Requested planes not available'   # extractplanes on RGB video, which has no luma plane (reference.md, Brightness)


def measure_rows(text, key, name):
    """(frame number, header pts, value) of each frame in a metadata=print log (text); VideoError on a value that is not a finite
    number or a frame header without an integer pts."""
    header, rows = None, []
    for line in text.splitlines():
        found = frame_header(line, name, read_time=False)
        if found:
            header = found
        elif header is not None and line.startswith(key + '='):
            try:
                value = Decimal(line.split('=', 1)[1]) if key == YAVG_KEY else float(line.split('=', 1)[1])
                pts = int(header[1])
            except (TypeError, ValueError, InvalidOperation):
                raise VideoError(f'{name} frame {header[0]} has no integer pts or no number for {key}') from None
            if not math.isfinite(value):
                raise VideoError(f'{name} has a non-finite {key} value on frame {header[0]}')
            rows.append((header[0], pts, value))
            header = None
    return rows


def check_measure_rows(rows, display, name):
    """Return the values of rows (measure_rows) when they are the display frames of display, in order; VideoError otherwise.

    The rows must be as many as the decoded frames, numbered 0..N-1, and each header pts relative to the first row must equal the
    decoded pts of the same frame relative to the first frame (FFmpeg filters see the stream time base, shifted to the file start)."""
    if not rows:
        raise VideoError(f'{name} has no frame values')
    if len(rows) != display.count:
        raise VideoError(f'{name} has {len(rows)} frames and the decoded timeline has {display.count}')
    p0, d0 = rows[0][1], display.timestamps[0]
    for k, ((n, pts, _), decoded) in enumerate(zip(rows, display.timestamps)):
        if n != k:
            raise VideoError(f'{name} has missing or out-of-order frame numbers (row {k} is frame {n})')
        if pts - p0 != decoded - d0:
            raise VideoError(f'{name} frame {k} is {pts - p0} ticks after its first frame, but decoded frame {k} is {decoded - d0} ticks '
                             'after the first frame, so the rows are not the frames of this video')
    return [value for _, _, value in rows]


if sys.platform == 'win32':
    # The CLI scripts can load separate copies of this module into the same process.
    _measurement_start_lock = vars(sys).setdefault('_video_breakdown_measurement_start_lock', Lock())


def _start_measurement(cmd, work):
    options = dict(cwd=work, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')
    if sys.platform != 'win32':
        return subprocess.Popen(cmd, **options)

    import ctypes
    kernel32 = ctypes.windll.kernel32
    # The child inherits the process error mode. Suppress the crash dialog so its exit can trigger the separate passes.
    sem_nogpfault_error_box = 0x0002
    with _measurement_start_lock:
        previous = kernel32.GetErrorMode()
        try:
            kernel32.SetErrorMode(previous | sem_nogpfault_error_box)
            return subprocess.Popen(cmd, **options)
        finally:
            kernel32.SetErrorMode(previous)


def _measure_pass(path, chains):
    """Run one FFmpeg pass over V:0 of path with one null output per filter chain; (return code, stderr, {log name: text})."""
    if len(chains) == 1:
        graph = f'[0:V:0]{chains[0]}[o0]'
    else:
        graph = (f'[0:V:0]split={len(chains)}' + ''.join(f'[i{k}]' for k in range(len(chains))) + ';' +
                 ';'.join(f'[i{k}]{chain}[o{k}]' for k, chain in enumerate(chains)))
    with tempfile.TemporaryDirectory(prefix='vb_measure_') as work:
        Path(work, 'graph.txt').write_text(graph, encoding='ascii')
        cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-xerror', '-i', os.path.abspath(path), '-/filter_complex', 'graph.txt']
        for k in range(len(chains)):
            cmd += ['-map', f'[o{k}]', '-f', 'null', '-']
        try:
            with _start_measurement(cmd, work) as process:
                try:
                    _, stderr = process.communicate()
                except BaseException:
                    process.kill()
                    raise
        except OSError as exc:
            raise VideoReadError(f'could not run ffmpeg on {path}: {exc}') from exc
        logs = {name: (Path(work) / name).read_text(encoding='utf-8', errors='replace') if (Path(work) / name).exists() else ''
                for name in ('scene.txt', 'yavg.txt')}
    return process.returncode, stderr, logs


def _measure_failed(path, stderr):
    return VideoReadError(f'ffmpeg could not measure the frames of {path}: {stderr.strip()[:300] or "it exited without a message"}')


def frame_measures(path, display, *, scene=True):
    """Scene score (None without scene) and 8-bit YAVG of every decoded V:0 frame of path, in display order: scene floats and YAVG decimal values.

    cuts.py and flash.py take their per-frame values from the video they judge, not from separately extracted logs, so the values
    and the timeline come from one file. The logs go to a temporary folder and are checked against display (probe_display_frames of
    the same file) with check_measure_rows. VideoError when FFmpeg fails or the rows differ.
    With scene, one pass feeds both chains through split. FFmpeg 9.0.1 exits abnormally on that split for some pixel formats (pal8,
    packed and semi-planar YUV, 15 and 16-bit RGB) while each chain alone runs, so when that pass fails each chain runs in its own
    pass: the values are then those of the two separate commands. RGB video is measured again with format=yuv444p in front of the
    YAVG chain."""
    logs = None
    if scene:
        for rgb in ('', _RGB):
            code, err, found = _measure_pass(path, [_SCENE_CHAIN, _YAVG_CHAIN.format(rgb=rgb)])
            if not code:
                logs = found
                break
            if rgb or _NO_LUMA not in err:
                break
    if logs is None:
        logs = {}
        if scene:
            code, err, found = _measure_pass(path, [_SCENE_CHAIN])
            if code:
                raise _measure_failed(path, err)
            logs['scene.txt'] = found['scene.txt']
        for rgb in ('', _RGB):
            code, err, found = _measure_pass(path, [_YAVG_CHAIN.format(rgb=rgb)])
            if not code:
                break
            if rgb or _NO_LUMA not in err:
                raise _measure_failed(path, err)
        logs['yavg.txt'] = found['yavg.txt']
    yavg = check_measure_rows(measure_rows(logs['yavg.txt'], YAVG_KEY, 'the YAVG log'), display, 'the YAVG log')
    if max(yavg) > 255:
        raise VideoError(f'the YAVG log of {path} has values up to {max(yavg):g}, above the 8-bit range')
    scores = check_measure_rows(measure_rows(logs['scene.txt'], SCENE_KEY, 'the scene log'), display, 'the scene log') if scene else None
    return scores, yavg


def flash_cap(limit, fps):
    """Flash length cap in frames: the exact product of the --flash-max time and the stream frame rate, rounded to the
    nearest frame with an exact .5 rounded down, and at least one frame. cuts.py and flash.py use the same rational fps."""
    return max(1, math.ceil(rational(limit) * rational(fps) - Fraction(1, 2)))


def mean_or_none(v):
    v = [float(x) for x in v if x is not None]
    return sum(v) / len(v) if v else None


def median_or_none(v):
    v = sorted(float(x) for x in v if x is not None); n = len(v)
    return None if not n else v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def text_or_na(v, spec='', width=0):
    # text of a value that may be None ('n/a'), right-aligned to width for tables
    return (format(v, spec) if v is not None else 'n/a').rjust(width)
