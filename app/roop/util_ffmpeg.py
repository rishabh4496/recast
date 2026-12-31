
import os
import subprocess
import roop.globals
import roop.utilities as util

from typing import List

_SAFE_DEMUXERS = "mov,matroska,avi,gif,webp_pipe,mp3,wav,aac,flac,ogg"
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



def create_gif_from_video(video_path: str, gif_path: str, target_fps: float = None):
    """Convert a video file to an optimised animated GIF.

    target_fps — if provided, use this frame rate instead of detecting it from
    the file.  Pass the known fps when converting from an intermediate temp MP4
    so we don't lose the original source timing through a second detect_fps call.
    """
    fps = target_fps if target_fps is not None else util.detect_fps(video_path)
    width, height = util.detect_dimensions(video_path)

    # Keep the larger dimension at its original size; auto-scale the other.
    if width >= height:
        scale = f'{width}:-1'
    else:
        scale = f'-1:{height}'

    run_ffmpeg([*_INPUT_OPTIONS, '-i', video_path, '-vf', f'fps={fps},scale={scale}:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse', '-loop', '0', gif_path])


def _probe(video: str, what: str, streams: str = '') -> list:
    """The values that ffprobe finds, as text."""
    try:
        found = subprocess.run([util.ffmpeg_executable('ffprobe'), '-v', 'error', *_INPUT_OPTIONS, *(['-select_streams', streams] if streams else []), '-show_entries', what,
                                '-of', 'default=nw=1:nk=1', video], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=0x08000000 if os.name == 'nt' else 0)
        return found.stdout.decode(errors='replace').split()
    except OSError:
        return []


def _picture_delay(video: str) -> float:
    """Seconds between the start of the file and its first picture."""
    try:
        return max(float(_probe(video, 'stream=start_time', 'v:0')[0]) - float(_probe(video, 'format=start_time')[0]), 0)
    except (IndexError, ValueError):
        return 0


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
    delay = _picture_delay(original_video)
    spans = [(first + delay, last + delay) for first, last in spans]
    length = ['-t', f'{sum(last - first for first, last in spans):.6f}']
    if len(spans) > 1:
        return _restore_cut_audio(silent_video, original_video, spans, length, final_video)
    begin, end = spans[0]

    def mux(tracks, *codec):
        pure_copy = "copy" in codec and "-c:a" not in codec
        return run_ffmpeg([*_INPUT_OPTIONS, '-i', silent_video, *_INPUT_OPTIONS, '-ss', f'{begin:.6f}', '-to', f'{end:.6f}', '-i', original_video,
                           '-map', '0:v:0', '-map', tracks, *codec, *length, final_video], copy=pure_copy)
    # Not every container can hold every audio format, so convert it if copying fails.
    # Phones add tracks that nothing else can read. Then the first one has to do.
    convert = ('-c:v', 'copy', '-c:a', _sound_codec(final_video))
    copy = ('-c', 'copy')
    if begin > 0:
        # Copied sound starts at the picture keyframe before `begin`. MP4 hides
        # that lead-in; MKV shows it, and the sound then runs seconds ahead.
        copy += ('-bsf:a', r'noise=drop=lt(pts\,0)')
    return any(mux(tracks, *codec) for tracks in ('1:a?', '1:a:0?') for codec in (copy, convert))


def _restore_cut_audio(silent_video, original_video, spans, length, final_video) -> bool:
    """restore_audio() for a video in which frames were left out: their sound goes, too."""
    paths, sounds, maps = [], [], []
    try:
        for track in range(len(_probe(original_video, 'stream=index', 'a'))):
            paths.append(f'{final_video}.{track}.pcm')
            with open(paths[-1], 'wb') as file:
                sound = _cut_sound(original_video, track, spans, file)
            if sound:
                kept = len(maps) // 4
                maps += ['-map', f'{kept + 2}:a:0', f'-map_metadata:s:a:{kept}', f'1:s:a:{track}']
                sounds += sound
        return run_ffmpeg([*_INPUT_OPTIONS, '-i', silent_video, *_INPUT_OPTIONS, '-i', original_video, *sounds, '-map', '0:v:0', *maps, '-map_metadata', '0',
                           '-c:v', 'copy', '-c:a', _sound_codec(final_video), *length, final_video])
    finally:
        for path in paths:
            if os.path.exists(path):
                os.remove(path)
