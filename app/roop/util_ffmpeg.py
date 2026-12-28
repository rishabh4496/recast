
import os
import subprocess
import cv2
import roop.globals
import roop.utilities as util

from typing import List

def run_ffmpeg(args: List[str]) -> bool:
    commands = ['ffmpeg', '-hide_banner', '-hwaccel', 'auto', '-y', '-loglevel', roop.globals.log_level]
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

    run_ffmpeg(['-i', video_path, '-vf', f'fps={fps},scale={scale}:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse', '-loop', '0', gif_path])


def _whole(video: str) -> list:
    """Options that end the result with the picture, whether the sound is shorter or longer."""
    cap = cv2.VideoCapture(video)
    frames, fps = cap.get(cv2.CAP_PROP_FRAME_COUNT), cap.get(cv2.CAP_PROP_FPS)
    cap.release()
    return ['-t', f'{frames / fps:.6f}'] if frames > 0 and fps > 0 else ['-shortest']


def _cut_sound(video: str, first: int, frames: int, skipped: list, fps: float, file) -> list:
    """Write the sound of `frames` frames to `file`, without that of the skipped ones,
    and return the ffmpeg options that read it. Empty if there is no sound."""
    decoder = subprocess.Popen(
        ['ffmpeg', '-v', 'error', '-ss', f'{first / fps:.6f}', '-i', video, '-t', f'{frames / fps:.6f}', '-map', '0:a:0',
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
        at, left_out = 0, set(skipped)
        for number in range(frames):
            end = round((number + 1) / fps * rate)
            sound = decoder.stdout.read((end - at) * channels * 2)
            at = end
            if number not in left_out:
                file.write(sound)
    return ['-f', 's16le', '-ar', str(rate), '-ac', str(channels), '-i', file.name]


def restore_audio_dropping_frames(
        intermediate_video: str, original_video: str,
        skipped_frame_indices: list, fps: float,
        trim_frame_start, trim_frame_end, final_video: str) -> bool:
    """Like restore_audio(), but leaves out the sound of the frames that were left
    out of the video, so that both stay in step. `skipped_frame_indices` counts
    from `trim_frame_start`, `fps` is the frame rate of the original."""
    if not skipped_frame_indices:
        return restore_audio(intermediate_video, original_video,
                             trim_frame_start, trim_frame_end, final_video)
    path = f'{final_video}.pcm'
    try:
        with open(path, 'wb') as file:
            first = trim_frame_start or 0
            sound = _cut_sound(original_video, first, trim_frame_end - first, skipped_frame_indices, fps, file)
        if not sound:
            return run_ffmpeg(['-i', intermediate_video, '-c', 'copy', final_video])
        return run_ffmpeg(['-i', intermediate_video, *sound, '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'copy',
                           '-c:a', _sound_codec(final_video), *_whole(intermediate_video), final_video])
    finally:
        if os.path.exists(path):
            os.remove(path)


def _sound_codec(video: str) -> str:
    return 'libopus' if video.lower().endswith('.webm') else 'aac'


def restore_audio(intermediate_video: str, original_video: str, trim_frame_start, trim_frame_end, final_video: str) -> bool:
    """Mux audio from *original_video* into *intermediate_video*, writing *final_video*.

    Uses -map 0:v:0 (video from the processed clip) and -map 1:a:0? (audio from
    the original source, optional so it silently succeeds on source-less files).
    trim_frame_start / trim_frame_end are used to seek the audio source to the
    correct position when the original was trimmed before processing.
    Returns True on success, False on failure.
    """
    fps = util.detect_fps(original_video)

    # Seek the audio source to match any trim that was applied before processing.
    audio_seek = []
    if trim_frame_start is not None:
        audio_seek += ['-ss', format(trim_frame_start / fps, ".2f")]
    else:
        audio_seek += ['-ss', '0']
    if trim_frame_end is not None:
        audio_seek += ['-to', format(trim_frame_end / fps, ".2f")]

    length = _whole(intermediate_video)

    def mux(*codec):
        return run_ffmpeg(
            ['-i', intermediate_video]
            + audio_seek
            + ['-i', original_video,
               *codec,
               '-map', '0:v:0',
               '-map', '1:a:0?',
               *length,
               final_video]
        )
    # Not every container can hold every audio format, so convert it if copying fails.
    return mux('-c', 'copy') or mux('-c:v', 'copy', '-c:a', _sound_codec(final_video))
