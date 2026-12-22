"""Opt-in local video drafts and incoming media processing. No publishing or model downloads."""
import argparse
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


_FFMPEG = ['ffmpeg', '-nostdin', '-loglevel', 'error', '-n']
_VIDEO_INPUT = ['-protocol_whitelist', 'file', '-format_whitelist', 'mov,matroska,webm']
_ERRORS = (OSError, subprocess.SubprocessError, ValueError)
ANALYSIS_SECONDS = 60


def create_video(slides, output, seconds=4, narration=None):
    """Render ordered images to a new local MP4. Slide timing determines total duration."""
    if os.getenv('VIDEO_CREATION_ENABLED') != '1':
        raise PermissionError('Set VIDEO_CREATION_ENABLED=1 to render a local draft')
    if not 1 <= len(slides) <= 20 or not isinstance(seconds, int) or not 1 <= seconds <= 30:
        raise ValueError('Expected 1–20 slides and 1–30 whole seconds per slide')
    duration = seconds * len(slides)
    if duration > 300:
        raise ValueError('Video exceeds 300 seconds; reduce slide count or seconds per slide')
    output = Path(output).absolute()
    if output.suffix.lower() != '.mp4' or output.exists():
        raise ValueError('Choose a new .mp4 path')
    from PIL import Image, ImageOps

    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        folder = Path(tmp)
        for i, slide in enumerate(slides):
            with Image.open(Path(slide), formats=('PNG', 'JPEG', 'WEBP')) as image:
                slide_image = ImageOps.exif_transpose(image).convert('RGBA')
                fitted = ImageOps.contain(slide_image, (1080, 1350))
                frame = Image.new('RGB', (1080, 1350), 'black')
                frame.paste(fitted, ((frame.width - fitted.width) // 2, (frame.height - fitted.height) // 2), fitted)
                frame.save(folder / f'{i:02}.png')
        args = [*_FFMPEG, '-framerate', f'1/{seconds}', '-i', str(folder / '%02d.png')]
        if narration:
            audio = Path(narration).resolve(strict=True)
            if not audio.is_file():
                raise ValueError('Expected a local narration file')
            args += ['-protocol_whitelist', 'file', '-format_whitelist', 'wav,mp3,mov',
                     '-i', str(audio), '-map', '0:v:0', '-map', '1:a:0', '-c:a', 'aac',
                     '-b:a', '128k', '-ar', '48000', '-ac', '2', '-af', 'apad']
        draft = folder / 'draft.mp4'
        subprocess.run([*args, '-vf', 'fps=24', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                        '-movflags', '+faststart', '-t', str(duration), str(draft)],
                       timeout=300, check=True)
        os.link(draft, output)  # Publish the completed file locally without overwriting an existing draft.
    return output


def _timeout(deadline, maximum):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('Video analysis budget exhausted')
    return min(maximum, remaining)


def _transcript(video, deadline):
    if os.getenv('VIDEO_TRANSCRIPTION_ENABLED') != '1':
        return ''
    model = Path(os.getenv('VIDEO_WHISPER_MODEL', ''))
    if not model.is_absolute() or not model.is_file() or not shutil.which('whisper-cli'):
        return ''
    wav = video.with_suffix('.wav')
    subprocess.run([*_FFMPEG, *_VIDEO_INPUT, '-i', str(video), '-t', '120', '-vn',
                    '-ar', '16000', '-ac', '1', '-c:a', 'pcm_s16le', str(wav)],
                   check=True, timeout=_timeout(deadline, 20), stderr=subprocess.DEVNULL)
    subprocess.run(['whisper-cli', '-m', str(model), '-f', str(wav), '-l', 'auto',
                    '-otxt', '-of', str(video)], check=True, timeout=_timeout(deadline, 90),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    text = Path(f'{video}.txt').read_text(encoding='utf-8')
    return ' '.join(text.split())[:800]


def analyze_video(raw, limit=4, *, deadline=None):
    """Sample each time segment's midpoint. Missing tools/audio must not cost other frames."""
    if os.getenv('VIDEO_ANALYSIS_ENABLED') != '1' or not raw or limit < 1:
        return [], ''
    if deadline is None:
        deadline = time.monotonic() + ANALYSIS_SECONDS
    if time.monotonic() >= deadline:
        return [], ''
    frames = []
    with tempfile.TemporaryDirectory() as tmp:
        video = Path(tmp) / 'input.mp4'
        video.write_bytes(raw)
        count = min(limit, 4)
        try:
            probe = subprocess.run(['ffprobe', '-v', 'error', *_VIDEO_INPUT, '-show_entries',
                                    'format=duration', '-of', 'csv=p=0', str(video)],
                                   check=True, capture_output=True, timeout=_timeout(deadline, 10))
            duration = float(probe.stdout)
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError('Unknown duration')
            offsets = [duration * ((i + 0.5) / count) for i in range(count)]
        except _ERRORS:
            offsets = [0]
        for i, offset in enumerate(offsets):
            image = video.with_name(f'{i}.jpg')
            try:
                subprocess.run([*_FFMPEG, *_VIDEO_INPUT, '-ss', f'{offset:.3f}', '-i', str(video),
                                '-vf', 'scale=720:720:force_original_aspect_ratio=decrease',
                                '-frames:v', '1', str(image)], check=True, timeout=_timeout(deadline, 15),
                               stderr=subprocess.DEVNULL)
                frames.append(image.read_bytes())
            except _ERRORS:
                continue
        try:
            transcript = _transcript(video, deadline)
        except _ERRORS:
            transcript = ''
    return frames, transcript


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Render a local slideshow; never publish.')
    parser.add_argument('slides', nargs='+')
    parser.add_argument('--output', required=True)
    parser.add_argument('--seconds', type=int, default=4)
    parser.add_argument('--narration')
    try:
        print(create_video(**vars(parser.parse_args())))
    except _ERRORS as exc:
        parser.error(str(exc))
