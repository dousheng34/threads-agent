"""Offline tests: generated media only, no accounts or model required."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

from PIL import Image

import video_tools as video


class VideoToolsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, DATA_DIR=tmp.name, THREADS_ACCOUNT='synthetic',
                         VIDEO_CREATION_ENABLED='0', VIDEO_ANALYSIS_ENABLED='0',
                         VIDEO_TRANSCRIPTION_ENABLED='0', VIDEO_WHISPER_MODEL='')
        env.start()
        self.addCleanup(env.stop)

    def test_default_off(self):
        for key in ('VIDEO_CREATION_ENABLED', 'VIDEO_ANALYSIS_ENABLED', 'VIDEO_TRANSCRIPTION_ENABLED'):
            del os.environ[key]
        with patch.object(video.subprocess, 'run') as run:
            self.assertEqual(video.analyze_video(b'video'), ([], ''))
            with self.assertRaises(PermissionError):
                video.create_video([], self.root / 'draft.mp4')
            run.assert_not_called()

    def test_duration_limit_and_narration_settings(self):
        os.environ['VIDEO_CREATION_ENABLED'] = '1'
        slide = self.root / 'slide.png'
        audio = self.root / 'voice.wav'
        output = self.root / 'draft.mp4'
        with self.assertRaisesRegex(ValueError, '300 seconds'):
            video.create_video([slide] * 20, output, 30)
        Image.new('RGB', (8, 10)).save(slide)
        audio.touch()
        with patch.object(video.subprocess, 'run') as run, patch.object(video.os, 'link'):
            video.create_video([slide] * 10, output, 30, audio)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index('-t') + 1], '300')
        self.assertEqual(args[args.index('-b:a') + 1], '128k')

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'ffmpeg suite required')
    def test_local_round_trip(self):
        os.environ.update(VIDEO_CREATION_ENABLED='1', VIDEO_ANALYSIS_ENABLED='1')
        slides = [self.root / f'{i}.png' for i in range(2)]
        for path, color in zip(slides, ['red', 'blue']):
            image = Image.new('RGBA', (8, 10), color)
            image.paste((255, 255, 255, 0), (0, 0, 2, 2))
            image.save(path)
        audio = self.root / 'silent.wav'
        with wave.open(str(audio), 'wb') as wav:
            wav.setparams((1, 2, 16000, 0, 'NONE', 'NONE'))
            wav.writeframes(bytes(32000))
        for i, narration in enumerate([None, audio]):
            output = video.create_video(slides, self.root / f'{i}.mp4', 1, narration)
            probe = json.loads(subprocess.check_output([
                'ffprobe', '-v', 'error', '-show_entries',
                'format=duration:stream=codec_name,sample_rate,channels', '-of', 'json', str(output)]))
            self.assertAlmostEqual(float(probe['format']['duration']), 2, delta=0.05)
            codecs = {s['codec_name']: s for s in probe['streams']}
            self.assertIn('h264', codecs)
            self.assertEqual('aac' in codecs, narration is not None)
            if narration:
                self.assertEqual(codecs['aac']['sample_rate'], '48000')
                self.assertEqual(codecs['aac']['channels'], 2)
            frames, text = video.analyze_video(output.read_bytes(), limit=2)
            self.assertEqual(text, '')
            self.assertEqual(len(frames), 2)
            for frame, channel in zip(frames, [0, 2]):
                with Image.open(io.BytesIO(frame)) as image:
                    self.assertGreater(image.getpixel((200, 200))[channel], 220)
                    self.assertLess(max(image.getpixel((30, 30))), 15)

            with self.assertRaises(ValueError):
                video.create_video(slides, output)

    def test_carousel_shares_video_deadline(self):
        import bot
        os.environ['VIDEO_ANALYSIS_ENABLED'] = '1'
        children = [{'media_type': 'VIDEO', 'media_url': str(i)} for i in range(4)]
        now = 0

        def timeout(cmd, **kwargs):
            nonlocal now
            if cmd[0] == 'ffprobe':
                now += 8
                raise ValueError('Unknown duration')
            now += kwargs['timeout']
            raise subprocess.TimeoutExpired(cmd, kwargs['timeout'])

        with patch.object(video.time, 'monotonic', side_effect=lambda: now), \
                patch.object(video.subprocess, 'run', side_effect=timeout), \
                patch.object(bot.requests, 'get') as get:
            get.return_value.content = b'video'
            blocks, _ = bot.media_blocks({'media_type': 'CAROUSEL', 'children': {'data': children},
                                          'thumbnail_url': 'preview'})
        self.assertFalse(blocks)
        self.assertEqual(now, video.ANALYSIS_SECONDS)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(get.call_args.kwargs['timeout'], 14)

    def test_intervals_and_local_model_only(self):
        model = self.root / 'local.bin'
        os.environ.update(VIDEO_ANALYSIS_ENABLED='1', VIDEO_TRANSCRIPTION_ENABLED='1',
                          VIDEO_WHISPER_MODEL=str(model))
        offsets = []

        def run(cmd, **kwargs):
            self.assertTrue(kwargs['timeout'])
            if cmd[0] == 'ffprobe':
                return subprocess.CompletedProcess(cmd, 0, stdout=b'80.0')
            if cmd[0] == 'whisper-cli':
                self.assertEqual(cmd[cmd.index('-m') + 1], str(model))
                Path(cmd[-1] + '.txt').write_text('hello\n' * 300)
            elif '-ss' in cmd:
                offsets.append(float(cmd[cmd.index('-ss') + 1]))
                Path(cmd[-1]).write_bytes(b'jpeg')
            else:
                self.assertTrue(model.exists())

        with patch.object(video.subprocess, 'run', side_effect=run), patch.object(video.shutil, 'which', return_value='whisper-cli'):
            self.assertEqual(video.analyze_video(b'video'), ([b'jpeg'] * 4, ''))
            self.assertEqual(offsets, [10, 30, 50, 70])
            model.touch()
            _, speech = video.analyze_video(b'video')
            self.assertTrue(speech.startswith('hello hello'))
            self.assertEqual(len(speech), 800)

    def test_prompt_and_thumbnail_fallback(self):
        import bot
        os.environ['VIDEO_ANALYSIS_ENABLED'] = '1'
        item = {'media_type': 'VIDEO', 'media_url': 'fake', 'thumbnail_url': 'thumb'}
        with patch.object(bot.requests, 'get') as get, patch.object(video, 'analyze_video') as analyze:
            get.return_value.content = b'video'
            analyze.return_value = ([b'jpeg'], 'test speech')
            blocks, note = bot.media_blocks(item)
            self.assertEqual(len(blocks), 1)
            self.assertIn('test speech', note)
            analyze.return_value = ([], '')
            with patch.object(bot, '_normalize_img_bytes', return_value=['thumbnail']):
                blocks, note = bot.media_blocks(item)
            self.assertEqual(blocks, ['thumbnail'])
            self.assertIn('превью', note)

    def test_probe_and_recognition_failure_keep_first_frame(self):
        os.environ['VIDEO_ANALYSIS_ENABLED'] = '1'

        def run(cmd, **kwargs):
            if cmd[0] == 'ffprobe':
                raise FileNotFoundError()
            self.assertEqual(float(cmd[cmd.index('-ss') + 1]), 0)
            Path(cmd[-1]).write_bytes(b'first frame')

        with patch.object(video.subprocess, 'run', side_effect=run), \
                patch.object(video, '_transcript', side_effect=subprocess.TimeoutExpired('whisper-cli', 90)):
            self.assertEqual(video.analyze_video(b'video'), ([b'first frame'], ''))
