---
name: video-breakdown-core
description: Check a video's decoded display timeline and find short brightness flashes in footage the user may study. Use for timeline validation, optional CFR normalization or flash candidates.
---

# video-breakdown core

Only analyse video the user has the right to study. Cut classification, reuse, effects analysis and the remaining commands are planned for the next release. Respond in the user's language.

## Setup

Use the verified Windows baseline of Python 3.14.5, FFmpeg 9.0.1 and ffprobe 9.0.1 on PATH. Both scripts load `scripts/vbrules.py` beside themselves. Run Python with `-I -B -X utf8`. Time normalization needs FFV1 and AAC encoders and, for VP8/VP9 input, libvpx/libvpx-vp9 decoders. See README.md for installation and tests.

## Workflow

1. For flash analysis, run `flash.py <workdir> --video <original>` first. If its input checks pass, report the original-based result and identify the source. Exit 0 means analysis completed or fewer than four frames were skipped; exit 1 is an input check, so continue to step 2; exit 2 is an argument or measurement error, so report it and stop.
2. Run `timecheck.py <video>` when timeline validation is needed, or after flash input checks reject the original. Exit 0 means it passes, 3 means normalization is needed, and 2 means a read or fix error. Report errors and retain the original.
3. For timeline diagnosis only, report the `timecheck.py` result and stop. Run `--fix` only when the user wants a normalized copy; if needed, preserve the original and choose a new unused path. Run `timecheck.py <video> --fix <new-output.mkv>` and use `--fps <rate>` if known. If it succeeds, decode the ASCII-escaped JSON path on `Created copy:` or `Using original:` and run `flash.py` on that selected video only if flash analysis was requested. If normalization fails, report the failure; when flash analysis was requested, run it on the original if not already attempted and report results only if its own input checks pass. CFR rounding can change candidates; identify the analysed file and use original PTS for original timing and cadence.
4. Report measured candidates separately from interpretation. Inspect each flash and its two preceding and two following frames before characterizing it. White-frame cuts, lightning and text inversions can also trigger candidates; a 4 fps sheet can miss a one-frame event.

## Limits

Flash candidates can start from the third frame and need a following darker frame. The brightness baseline uses the preceding frame and, when available, the nearest earlier frame outside detected flashes from frame three onward. Inspect the first two frames directly for flashes at the start. Timeline validation decodes the full selected track. A fix adds temporary disk use, a lossless video encode and full picture checks. `--fix` selects the first moving-picture and first audio track. It re-encodes audio as AAC at 192 kb/s and may fill gaps with silence. It refuses to encode if the selected audio begins before the first picture or if the audio start cannot be verified. If normalization is needed, decoded full-range `yuvj` formats, including some H.264 and HEVC, exit 2 before encoding. It also rejects HDR10+ and stops if correspondence, frame metadata, display transforms or the timeline cannot be verified. See the README for limits on single-frame stills, shared output folders and transparent footage.
