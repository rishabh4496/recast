
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
import roop.globals
import roop.utilities as util

from typing import List

_SAFE_DEMUXERS = "mov,matroska,avi,gif,webp_pipe,mp3,wav,aac,flac,ogg,srt"
_INPUT_OPTIONS = ["-protocol_whitelist", "file,pipe", "-format_whitelist", _SAFE_DEMUXERS]

def run_ffmpeg(args: List[str], copy: bool = False) -> bool:
    commands = [util.ffmpeg_executable('ffmpeg'), '-hide_banner']
    if not copy:
        commands.extend(['-hwaccel', 'auto'])
    commands.extend(['-y', '-loglevel', roop.globals.log_level])
    commands.extend(args)
    print("Running ffmpeg")
    try:
        kwargs: dict = {
            'stdout': subprocess.PIPE,
            'stderr': subprocess.STDOUT,
        }
        # CREATE_NO_WINDOW prevents the asyncio ProactorEventLoop on Windows from
        # raising ConnectionResetError (WinError 10054) when the subprocess pipe closes.
        if os.name == 'nt':
            kwargs['creationflags'] = 0x08000000
        result = subprocess.run(commands, **kwargs)
        if result.returncode != 0:
            print("Running ffmpeg failed! Commandline:")
            print(" ".join(commands))
            if result.stdout:
                print("FFmpeg output:")
                print(result.stdout.decode(errors='replace'))
            return False
        return True
    except Exception as e:
        print("Running ffmpeg failed! Commandline:")
        print(" ".join(commands))
        print(f"Error: {e}")
    return False



        #     filter += f'[{i}:v:0][{i}:a:0]'
        # run_ffmpeg([" ".join(inputs), '-filter_complex', f'"{filter}concat=n={len(videos)}:v=1:a=1[outv][outa]"', '-map', '"[outv]"', '-map', '"[outa]"', dest_filename])    



def create_gif_from_video(video_path: str, gif_path: str, target_fps: float = None,
                         preserve_timing: bool = False) -> bool:
    """Convert a video file to an optimised animated GIF.

    target_fps — if provided, use this frame rate instead of detecting it from
    the file.  Pass the known fps when converting from an intermediate temp MP4
    so we don't lose the original source timing through a second detect_fps call.
    """
    fps = target_fps if target_fps is not None else util.detect_fps(video_path)
    if not fps or fps <= 0:
        fps = 10.0
    width, height = util.detect_dimensions(video_path)
    if width <= 0 or height <= 0:
        return False

    # Keep the larger dimension at its original size; auto-scale the other.
    if width >= height:
        scale = f'{width}:-1'
    else:
        scale = f'-1:{height}'

    timing = [] if not preserve_timing else ['-fps_mode', 'vfr', '-enc_time_base', '1/100']
    frame_rate = '' if preserve_timing else f'fps={fps},'
    return run_ffmpeg([*_INPUT_OPTIONS, '-i', video_path, '-vf', f'{frame_rate}scale={scale}:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse', *timing, '-loop', '0', gif_path])


def _probe(video: str, what: str, streams: str = '', read_intervals: str = '') -> list:
    """The values that ffprobe finds, as text."""
    try:
        found = subprocess.run([util.ffmpeg_executable('ffprobe'), '-v', 'error', *_INPUT_OPTIONS,
                                *(['-select_streams', streams] if streams else []),
                                *(['-read_intervals', read_intervals] if read_intervals else []),
                                *(['-show_packets'] if what.startswith('packet=') else []), '-show_entries', what,
                                '-of', 'default=nw=1:nk=1', video], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=0x08000000 if os.name == 'nt' else 0)
        return found.stdout.decode(errors='replace').split()
    except OSError:
        return []


def _picture_delay(video: str) -> float:
    """Seconds between the start of the file and its first picture."""
    try:
        file_start = float(_probe(video, 'format=start_time')[0])
    except (IndexError, ValueError):
        file_start = 0.0
    try:
        # Matroska can report a zero stream start even when the first picture
        # packet is later. Probe just that packet instead of trusting metadata.
        picture_start = float(_probe(video, 'packet=pts_time', 'V:0', read_intervals='%+#1')[0])
    except (IndexError, ValueError):
        try:
            picture_start = float(_probe(video, 'stream=start_time', 'V:0')[0])
        except (IndexError, ValueError):
            return 0
    return max(picture_start - file_start, 0)


def _cut_sound(video: str, track: int, spans: list, file) -> list:
    """Write what one sound track plays in `spans` to `file`, and return the ffmpeg
    options that read it. Empty if the track cannot be read."""
    begin = spans[0][0]
    decoder = subprocess.Popen(
        [util.ffmpeg_executable('ffmpeg'), '-v', 'error', *_INPUT_OPTIONS, '-ss', f'{begin:.6f}', '-i', video, '-t', f'{spans[-1][1] - begin:.6f}', '-map', f'0:a:{track}',
         '-af', 'aresample=async=1:first_pts=0', '-c:a', 'pcm_s16le', '-f', 'wav', '-'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=0x08000000 if os.name == 'nt' else 0)
    with decoder:
        head = decoder.stdout.read(24 + 4)
        if len(head) < 28:
            return []
        channels, rate = int.from_bytes(head[22:24], 'little'), int.from_bytes(head[24:28], 'little')
        while not head.endswith(b'data'):
            byte = decoder.stdout.read(1)
            if not byte:
                return []
            head += byte
        decoder.stdout.read(4)
        at = 0

        def take(end):
            nonlocal at
            end = max(round((end - begin) * rate), at)
            while at < end:
                sound = decoder.stdout.read(min(end - at, rate) * channels * 2)
                if not sound:
                    break
                at += len(sound) // (channels * 2)
                yield sound
        for first, last in spans:
            for _ in take(first):
                pass
            for sound in take(last):
                file.write(sound)
    return ['-f', 's16le', '-ar', str(rate), '-ac', str(channels), '-i', file.name]


def _sound_codec(video: str) -> str:
    return 'libopus' if video.lower().endswith('.webm') else 'aac'


def restore_audio(silent_video: str, original_video: str, spans: list, final_video: str) -> bool:
    """Put all sound tracks of *original_video* under *silent_video*, writing *final_video*.

    `spans` are the seconds of the original that the video shows, [(from, to)],
    counted from its first picture. The result ends with the picture, whether
    the sound is shorter or longer. True on success, also without any sound.
    """
    if not spans:
        return False
    source_spans = list(spans)
    delay = _picture_delay(original_video)
    spans = [(first + delay, last + delay) for first, last in spans]
    length = ['-t', f'{sum(last - first for first, last in spans):.6f}']
    if len(spans) > 1:
        restored = _restore_cut_audio(silent_video, original_video, spans, length, final_video)
    else:
        begin, end = spans[0]
        tags = _tag_args(original_video)

        def mux(tracks, *codec):
            pure_copy = "copy" in codec and "-c:a" not in codec
            return run_ffmpeg([*_INPUT_OPTIONS, '-i', silent_video, *_INPUT_OPTIONS, '-ss', f'{begin:.6f}', '-to', f'{end:.6f}', '-i', original_video,
                               '-map', '0:v:0', '-map', tracks, *tags, *codec, *length, final_video], copy=pure_copy)
        # Not every container can hold every audio format, so convert it if copying fails.
        # Phones add tracks that nothing else can read. Then the first one has to do.
        convert = ('-c:v', 'copy', '-c:a', _sound_codec(final_video))
        copy = ('-c', 'copy')
        if begin > 0:
            # Copied sound starts at the picture keyframe before `begin`. MP4 hides
            # that lead-in; MKV shows it, and the sound then runs seconds ahead.
            copy += ('-bsf:a', r'noise=drop=lt(pts\,0)')
        restored = any(mux(tracks, *codec) for tracks in ('1:a?', '1:a:0?') for codec in (copy, convert))
    if restored:
        restore_subtitles(original_video, source_spans, final_video)
    return restored


# What describes the film goes along. Where and with what it was shot does not.
_SAFE_FORMAT_TAGS = {
    "title", "artist", "album", "album_artist", "composer", "performer", "genre", "date", "year", "track", "disc",
    "comment", "description", "synopsis", "copyright", "grouping", "show", "season_number", "episode_id",
    "episode_sort", "network", "publisher",
}


def _tag_args(original_video: str) -> list[str]:
    """Muxer arguments: the original's descriptive tags and nothing else of its file tags."""
    tags = {}
    try:
        result = subprocess.run(
            [util.ffmpeg_executable('ffprobe'), '-v', 'error', *_INPUT_OPTIONS,
             '-show_entries', 'format_tags', '-of', 'json', original_video],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
            creationflags=0x08000000 if os.name == 'nt' else 0)
        if result.returncode == 0:
            tags = json.loads(result.stdout or b'{}').get('format', {}).get('tags', {})
    except (OSError, ValueError, subprocess.SubprocessError):
        pass    # the tags are extra, the sound is not
    args = ['-map_metadata:g', '-1']
    for key, value in tags.items():
        if key.casefold() in _SAFE_FORMAT_TAGS and '\x00' not in str(value):
            args += ['-metadata', f'{key.casefold()}={value}']
    return args


_TEXT_SUBTITLE_CODECS = {
    "ass", "eia_608", "eia_708", "jacosub", "microdvd", "mov_text", "mpl2",
    "pjs", "realtext", "sami", "srt", "ssa", "stl", "subrip", "text", "webvtt",
}
_SRT_CUE = re.compile(
    r"(?m)^\s*\d+\s*\r?\n"
    r"(\d{2,}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*"
    r"(\d{2,}:\d{2}:\d{2}[,.]\d{3})(?:[^\r\n]*)\r?\n"
    r"(.*?)(?=\r?\n\s*\r?\n|\Z)", re.DOTALL)


def _subtitle_time(value: str) -> float:
    hours, minutes, rest = value.replace(',', '.').split(':')
    return int(hours) * 3600 + int(minutes) * 60 + float(rest)


def _subtitle_stamp(seconds: float) -> str:
    millis = max(0, round(seconds * 1000))
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    whole, millis = divmod(millis, 1000)
    return f'{hours:02d}:{minutes:02d}:{whole:02d},{millis:03d}'


def _subtitle_cues(srt: str) -> list[tuple[float, float, str]]:
    cues = []
    for match in _SRT_CUE.finditer(srt.lstrip('\ufeff')):
        text = match.group(3).strip()
        if text:
            cues.append((_subtitle_time(match.group(1)), _subtitle_time(match.group(2)), text))
    return cues


def _retime_subtitles(cues: list[tuple[float, float, str]], spans: list[tuple[float, float]]) -> str:
    rows, output_at = [], 0.0
    for source_start, source_end in spans:
        for cue_start, cue_end, text in cues:
            start, end = max(cue_start, source_start), min(cue_end, source_end)
            if end <= start:
                continue
            rows.append((output_at + start - source_start, output_at + end - source_start, text))
        output_at += source_end - source_start
    return ''.join(f'{index}\n{_subtitle_stamp(start)} --> {_subtitle_stamp(end)}\n{text}\n\n'
                   for index, (start, end, text) in enumerate(rows, 1))


def _subtitle_streams(video: str) -> list[dict]:
    try:
        result = subprocess.run(
            [util.ffmpeg_executable('ffprobe'), '-v', 'error', *_INPUT_OPTIONS, '-select_streams', 's',
             '-show_entries', 'stream=codec_name:stream_tags=language,title', '-of', 'json', video],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
            creationflags=0x08000000 if os.name == 'nt' else 0)
        if result.returncode:
            return []
        return [dict(stream, _ordinal=ordinal)
                for ordinal, stream in enumerate(json.loads(result.stdout or b'{}').get('streams', []))
                if stream.get('codec_name') in _TEXT_SUBTITLE_CODECS]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def _extract_subtitle(video: str, track: int) -> str:
    result = subprocess.run(
        [util.ffmpeg_executable('ffmpeg'), '-hide_banner', '-nostdin', '-v', 'error', *_INPUT_OPTIONS,
         '-i', video, '-map', f'0:s:{track}', '-c:s', 'srt', '-f', 'srt', 'pipe:1'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
        creationflags=0x08000000 if os.name == 'nt' else 0)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors='replace'))
    return result.stdout.decode('utf-8-sig', errors='replace')


def restore_subtitles(original_video: str, spans: list, final_video: str) -> bool:
    """Add text subtitles remapped across the source spans; subtitle errors are optional."""
    suffix = Path(final_video).suffix.lower()
    codec = {'.mp4': 'mov_text', '.m4v': 'mov_text', '.mov': 'mov_text',
             '.mkv': 'srt', '.webm': 'webvtt'}.get(suffix)
    if not spans or not codec:
        return False
    delay = _picture_delay(original_video)
    spans = [(first + delay, last + delay) for first, last in spans]
    if _subtitle_streams(final_video):
        return False  # restore_audio() may already have added these tracks
    streams = _subtitle_streams(original_video)
    if not streams:
        return False
    prepared = []
    for track, stream in enumerate(streams):
        try:
            cues = _subtitle_cues(_extract_subtitle(original_video, int(stream.get('_ordinal', track))))
            retimed = _retime_subtitles(cues, spans)
            if retimed:
                prepared.append((retimed, stream))
        except (OSError, RuntimeError, subprocess.SubprocessError):
            continue
    if not prepared:
        return False
    final_path = Path(final_video)
    try:
        with tempfile.TemporaryDirectory(prefix='subtitles-', dir=final_path.parent) as folder:
            folder = Path(folder)
            sidecars = []
            for index, (contents, _) in enumerate(prepared):
                sidecar = folder / f'subtitle-{index}.srt'
                sidecar.write_text(contents, 'utf-8')
                sidecars.append(sidecar)
            temporary = folder / f'with-subtitles{suffix}'
            args = [*_INPUT_OPTIONS, '-i', final_video]
            for sidecar in sidecars:
                args += ['-i', str(sidecar)]
            args += ['-map', '0']
            args += [arg for index in range(len(sidecars)) for arg in ('-map', f'{index + 1}:s:0')]
            args += ['-map_metadata', '0', '-c', 'copy', '-c:s', codec]
            existing = len(_subtitle_streams(final_video))
            for index, (_, stream) in enumerate(prepared):
                output_track = existing + index
                tags = stream.get('tags') or {}
                if tags.get('language'):
                    args += [f'-metadata:s:s:{output_track}', f'language={tags["language"]}']
                if tags.get('title'):
                    args += [f'-metadata:s:s:{output_track}', f'title={tags["title"]}']
            if suffix in {'.mp4', '.m4v', '.mov'}:
                args += ['-movflags', '+faststart']
            args.append(str(temporary))
            if not run_ffmpeg(args, copy=True) or not temporary.is_file() or not temporary.stat().st_size:
                return False
            os.replace(temporary, final_path)
            return True
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        return False


def _restore_cut_audio(silent_video, original_video, spans, length, final_video) -> bool:
    """restore_audio() for a video in which frames were left out: their sound goes, too."""
    sounds, maps = [], []
    final_path = Path(final_video)
    final_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="audio-cuts-", dir=final_path.parent) as temporary:
        temporary = Path(temporary)
        audio_tracks = len(_probe(original_video, 'stream=index', 'a'))
        for track in range(audio_tracks):
            pcm_path = temporary / f'{track}.pcm'
            with pcm_path.open('wb') as file:
                sound = _cut_sound(original_video, track, spans, file)
            if sound:
                kept = len(maps) // 4
                maps += ['-map', f'{kept + 2}:a:0', f'-map_metadata:s:a:{kept}', f'1:s:a:{track}']
                sounds += sound
        if audio_tracks and not sounds:
            return False
        return run_ffmpeg([*_INPUT_OPTIONS, '-i', silent_video, *_INPUT_OPTIONS, '-i', original_video, *sounds, '-map', '0:v:0', *maps, *_tag_args(original_video),
                           '-c:v', 'copy', '-c:a', _sound_codec(final_video), *length, final_video])
