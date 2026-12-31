"""
FFMPEG_Writer - write set of frames to video file

original from
https://github.com/Zulko/moviepy/blob/master/moviepy/video/io/ffmpeg_writer.py

removed unnecessary dependencies

The MIT License (MIT)

Copyright (c) 2015 Zulko
Copyright (c) 2023 Janvarev Vladislav
"""
from __future__ import annotations

import os
import queue
import subprocess as sp
import threading
from typing import TYPE_CHECKING

import numpy as np
from roop.utilities import ffmpeg_executable

if TYPE_CHECKING:
    from .splice_merge import EncoderSettings

PIPE = -1
STDOUT = -2
DEVNULL = -3

_DEFAULT_FFMPEG_BINARY = ffmpeg_executable("ffmpeg")
FFMPEG_BINARY = _DEFAULT_FFMPEG_BINARY

def quality_args(codec, quality, size=None):
    """NVIDIA's encoders silently ignore -crf; their equivalent is -cq.

    They also need a high ceiling for the bitrate: without one, ffmpeg holds H.264 at about 12 Mbit/s,
    so a lower -cq changes nothing and fine grain is lost. `size` is (width, height) of the picture.
    """
    if not codec.endswith('_nvenc'):
        return ['-crf', str(quality)]
    top = 60 if size and size[0] * size[1] <= 1920 * 1088 else 160
    return ['-preset', 'p4', '-tune', 'hq', '-rc', 'vbr', '-cq', str(quality),
            '-b:v', '0', '-maxrate', f'{top}M', '-bufsize', f'{2 * top}M']


# the largest side that each of NVIDIA's encoders takes; below 160 they refuse the picture too
NVENC_SIDES = {'h264_nvenc': 4096, 'hevc_nvenc': 8192}
_encodes = {}
_STOP_WRITER = object()


def usable(codec, size=None):
    """`codec`, or the processor's encoder for the same kind of file where NVIDIA's cannot do the work:
    no NVIDIA card, a driver that is too old, or a picture that is too small or too large."""
    if codec not in NVENC_SIDES:
        return codec
    if codec not in _encodes:
        try:
            _encodes[codec] = sp.run(
                [FFMPEG_BINARY, '-v', 'error', '-f', 'lavfi', '-i', 'color=s=256x256', '-frames:v', '1',
                 '-c:v', codec, *quality_args(codec, 23), '-pix_fmt', 'yuv420p', '-f', 'null', '-'],
                stdout=DEVNULL, stderr=DEVNULL, timeout=30,
                creationflags=0x08000000 if os.name == 'nt' else 0).returncode == 0
        except (OSError, sp.SubprocessError):
            _encodes[codec] = False
    fits = size is None or (min(size) >= 160 and max(size) <= NVENC_SIDES[codec])
    if _encodes[codec] and fits:
        return codec
    return 'libx264' if codec == 'h264_nvenc' else 'libx265'


class FFMPEG_VideoWriter:
    """ A class for FFMPEG-based video writing.

    A class to write videos using ffmpeg. ffmpeg will write in a large
    choice of formats.

    Parameters
    -----------

    filename
      Any filename like 'video.mp4' etc. but if you want to avoid
      complications it is recommended to use the generic extension
      '.avi' for all your videos.

    size
      Size (width,height) of the output video in pixels.

    fps
      Frames per second in the output video file.

    codec
      FFMPEG codec. It seems that in terms of quality the hierarchy is
      'rawvideo' = 'png' > 'mpeg4' > 'libx264'
      'png' manages the same lossless quality as 'rawvideo' but yields
      smaller files. Type ``ffmpeg -codecs`` in a terminal to get a list
      of accepted codecs.

      Note for default 'libx264': by default the pixel format yuv420p
      is used. If the video dimensions are not both even (e.g. 720x405)
      another pixel format is used, and this can cause problem in some
      video readers.

    audiofile
      Optional: The name of an audio file that will be incorporated
      to the video.

    preset
      Sets the time that FFMPEG will take to compress the video. The slower,
      the better the compression rate. Possibilities are: ultrafast,superfast,
      veryfast, faster, fast, medium (default), slow, slower, veryslow,
      placebo.

    bitrate
      Only relevant for codecs which accept a bitrate. "5000k" offers
      nice results in general.

    """

    def __init__(self, filename, size, fps, codec="libx265", crf=14, audiofile=None,
                 preset="medium", bitrate=None,
                 logfile=None, threads=None, ffmpeg_params=None,
                 encoder_settings: EncoderSettings | None = None):

        if logfile is None:
            logfile = sp.PIPE

        self.filename = filename
        if encoder_settings is not None:
            codec = encoder_settings.codec
        self.codec = codec
        self._frame_bytes = size[0] * size[1] * 3
        self.ext = self.filename.split(".")[-1]
        w = size[0] - 1 if size[0] % 2 != 0 else size[0]
        h = size[1] - 1 if size[1] % 2 != 0 else size[1]


        ffmpeg_bin = FFMPEG_BINARY if FFMPEG_BINARY != _DEFAULT_FFMPEG_BINARY else ffmpeg_executable("ffmpeg")

        # order is important
        cmd = [
            ffmpeg_bin,
            '-hide_banner',
            '-hwaccel', 'auto',
            '-y',
            '-loglevel', 'error' if logfile == sp.PIPE else 'info',
            '-f', 'rawvideo',
            '-vcodec', 'rawvideo',
            '-s', '%dx%d' % (size[0], size[1]),
            #'-pix_fmt', 'rgba' if withmask else 'rgb24',
            '-pix_fmt', 'bgr24',
            '-r', str(fps),
            '-an',
        ]
        if codec.endswith('_nvenc'):
            cmd.extend(['-filter_threads', '2'])
        cmd.extend(['-i', '-'])

        if audiofile is not None:
            cmd.extend([
                '-i', audiofile,
                '-acodec', 'copy'
            ])

        cmd.extend([
            '-vcodec', codec,
            *quality_args(codec, crf, size)
            #'-preset', preset,
        ])
        if encoder_settings is not None:
            repeat = 1 if encoder_settings.in_band_ps else 0
            if encoder_settings.codec_family == "hevc":
                if codec.endswith("_nvenc"):
                    cmd.extend(['-forced-idr', '1', '-force_key_frames', 'expr:eq(n,0)'])
                else:
                    cmd.extend(['-x265-params', f'open-gop=0:repeat-headers={repeat}'])
            elif encoder_settings.codec_family == "h264":
                if codec.endswith("_nvenc"):
                    cmd.extend(['-forced-idr', '1', '-force_key_frames', 'expr:eq(n,0)'])
                else:
                    cmd.extend(['-x264-params', f'open-gop=0:repeat-headers={repeat}'])
            # Closed-GOP without B-frames keeps DTS == PTS at Smart-Splice seams.
            cmd.extend(['-bf', '0', '-g', '300', '-keyint_min', '1', '-sc_threshold', '0'])
            cmd.extend(list(encoder_settings.extra_args or ()))
        if ffmpeg_params is not None:
            cmd.extend(ffmpeg_params)
        if bitrate is not None:
            cmd.extend([
                '-b', bitrate
            ])

        if encoder_settings is None:
            # Preserve the legacy default path for callers that do not opt in.
            cmd.extend(['-vf', f'scale={w}:{h}:out_color_matrix=bt709:out_range=tv,'
                        'setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709'])
        else:
            matrix = encoder_settings.color_space
            matrix = {'smpte170m': 'bt601', 'bt470bg': 'bt601', 'unknown': None}.get(matrix, matrix)
            color_range = {'pc': 'full', 'tv': 'limited', 'unknown': None}.get(encoder_settings.color_range,
                                                                               encoder_settings.color_range)
            filters = [f'scale={w}:{h}']
            scale_options = []
            if matrix:
                scale_options.append(f'out_color_matrix={matrix}')
            if color_range:
                scale_options.append(f'out_range={color_range}')
            if scale_options:
                filters[0] += ':' + ':'.join(scale_options)
            params = []
            if color_range:
                params.append(f'range={color_range}')
            if encoder_settings.color_primaries:
                params.append(f'color_primaries={encoder_settings.color_primaries}')
            if encoder_settings.color_transfer:
                params.append(f'color_trc={encoder_settings.color_transfer}')
            if encoder_settings.color_space:
                params.append(f'colorspace={encoder_settings.color_space}')
            if params:
                filters.append('setparams=' + ':'.join(params))
            cmd.extend(['-vf', ','.join(filters)])

        if threads is not None:
            cmd.extend(["-threads", str(threads)])
        elif codec.endswith('_nvenc'):
            cmd.extend(['-threads', '2'])

        cmd.extend(['-pix_fmt', encoder_settings.pix_fmt if encoder_settings is not None else 'yuv420p'])
        if encoder_settings is not None:
            for option, value in (('-color_range', encoder_settings.color_range),
                                  ('-colorspace', encoder_settings.color_space),
                                  ('-color_trc', encoder_settings.color_transfer),
                                  ('-color_primaries', encoder_settings.color_primaries)):
                if value and value not in ('unknown', 'unspecified', 'reserved', 'gbr'):
                    cmd.extend([option, value])
        cmd.extend([
            filename
        ])

        test = str(cmd)
        print(test)

        popen_params = {"stdout": DEVNULL,
                        "stderr": logfile,
                        "stdin": sp.PIPE,
                        "bufsize": max(self._frame_bytes, 1 << 20)}

        # This was added so that no extra unwanted window opens on windows
        # when the child process is created
        if os.name == "nt":
            popen_params["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        
        self.proc = sp.Popen(cmd, **popen_params)

        self._frames = queue.Queue(maxsize=8)
        self._writer_error = None
        self._writer_error_lock = threading.Lock()
        self._stderr_parts = []
        self._stderr_bytes = 0
        self._stderr_lock = threading.Lock()
        self._stderr_thread = None
        if self.proc.stderr is not None:
            self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
            self._stderr_thread.start()
        self._writer_thread = threading.Thread(target=self._write_frames, daemon=True)
        self._writer_thread.start()


    def _drain_stderr(self):
        stream = self.proc.stderr
        read = getattr(stream, 'read1', stream.read)
        limit = 65536
        while True:
            chunk = read(4096)
            if not isinstance(chunk, (bytes, bytearray)) or not chunk:
                return
            with self._stderr_lock:
                self._stderr_parts.append(chunk)
                self._stderr_bytes += len(chunk)
                while self._stderr_bytes > limit and len(self._stderr_parts) > 1:
                    dropped = self._stderr_parts.pop(0)
                    self._stderr_bytes -= len(dropped)


    def _stderr_output(self):
        with self._stderr_lock:
            return b''.join(self._stderr_parts)


    def _get_writer_error(self):
        with self._writer_error_lock:
            return self._writer_error


    def _store_writer_error(self, error):
        with self._writer_error_lock:
            if self._writer_error is None:
                self._writer_error = error


    def _write_frames(self):
        while True:
            frame = self._frames.get()
            try:
                if frame is _STOP_WRITER:
                    return
                remaining = frame
                while remaining:
                    written = self.proc.stdin.write(remaining)
                    if written is None or written <= 0:
                        raise BrokenPipeError('FFmpeg stdin stopped accepting frame data')
                    remaining = remaining[written:]
            except Exception as error:
                self._store_writer_error(error)
                # Release any producers waiting for queue capacity after a pipe failure.
                while True:
                    try:
                        self._frames.get_nowait()
                    except queue.Empty:
                        break
                    else:
                        self._frames.task_done()
                return
            finally:
                self._frames.task_done()


    def _write_error_message(self, error):
        ffmpeg_error = self._stderr_output()
        message = (str(error) + ("\n\nroop unleashed error: FFMPEG encountered "
                                  "the following error while writing file %s:"
                                  "\n\n %s" % (self.filename, str(ffmpeg_error))))

        if b"Unknown encoder" in ffmpeg_error:
            message += ("\n\nThe video export failed because FFMPEG didn't find the specified "
                        "codec for video encoding (%s). Please install this codec or change the "
                        "codec when calling write_videofile. For instance:\n"
                        "  >>> clip.write_videofile('myvid.webm', codec='libvpx')") % self.codec
        elif b"incorrect codec parameters ?" in ffmpeg_error:
            message += ("\n\nThe video export failed, possibly because the codec specified for the video "
                        "(%s) is not compatible with the given extension (%s). Please specify a valid "
                        "'codec' argument in write_videofile. This would be 'libx264' or 'mpeg4' for mp4, "
                        "'libtheora' for ogv, 'libvpx for webm. Another possible reason is that the audio "
                        "codec was not compatible with the video codec. For instance the video extensions "
                        "'ogv' and 'webm' only allow 'libvorbis' (default) as a video codec.") % (self.codec, self.ext)
        elif b"encoder setup failed" in ffmpeg_error:
            message += ("\n\nThe video export failed, possibly because the bitrate you specified "
                        "was too high or too low for the video codec.")
        elif b"Invalid encoder type" in ffmpeg_error:
            message += "\n\nThe video export failed because the codec or file extension you provided is not a video"
        return IOError(message)


    def _raise_writer_error(self):
        error = self._get_writer_error()
        if error is not None:
            raise self._write_error_message(error) from error


    def write_frame(self, img_array):
        """ Writes one frame in the file."""
        self._raise_writer_error()
        if self.proc is None:
            raise ValueError('Cannot write a frame after the FFmpeg writer is closed')
        frame = memoryview(np.ascontiguousarray(img_array)).cast('B')
        while True:
            try:
                self._frames.put(frame, timeout=0.5)
                break
            except queue.Full:
                self._raise_writer_error()
                if self.proc.poll() is not None:
                    self._raise_writer_error()
                    raise BrokenPipeError(f'FFmpeg exited unexpectedly (code {self.proc.returncode})')
        self._raise_writer_error()

    def close(self):
        """Finish the file and return ffmpeg's exit code."""
        return_code = 0
        if self.proc:
            while self._writer_thread.is_alive():
                try:
                    self._frames.put(_STOP_WRITER, timeout=0.5)
                    break
                except queue.Full:
                    if self.proc.poll() is not None:
                        break
            self._writer_thread.join(timeout=30.0)
            if self._writer_thread.is_alive():
                try:
                    self.proc.kill()
                except OSError:
                    pass
                self._writer_thread.join(timeout=5.0)
            try:
                self.proc.stdin.flush()
            except OSError as error:
                self._store_writer_error(error)
            try:
                self.proc.stdin.close()
            except OSError as error:
                self._store_writer_error(error)
            return_code = self.proc.wait()
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=5.0)
            if self.proc.stderr is not None:
                self.proc.stderr.close()

        self.proc = None
        self._raise_writer_error()
        return return_code

    # Support the Context Manager protocol, to ensure that resources are cleaned up.

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()



    
