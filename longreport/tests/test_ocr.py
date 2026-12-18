"""No installed OCR program or data files needed."""
from io import BytesIO
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from PIL import Image

from longreport.ocr import recognize


def picture(fmt='PNG'):
    out = BytesIO()
    Image.new('RGB', (18, 12), 'white').save(out, fmt)
    return out.getvalue()


@patch('longreport.ocr.subprocess.run')
class OcrTest(unittest.TestCase):
    config = dict(enabled=True, executable=str(Path.cwd() / 'Test OCR' / 'tesseract.exe'),
                  language='chi_sim+eng', timeout_seconds=20)

    def test_recognize_images_over_pipes(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, ' 编号 A-012\r\n12.0 \n'.encode(), b'')
        for fmt in ('PNG', 'JPEG'):
            image = picture(fmt)
            self.assertEqual(recognize(image, self.config), '编号 A-012\r\n12.0')
            args, options = run.call_args
            self.assertEqual(args[0], [self.config['executable'], 'stdin', 'stdout', '-l', 'chi_sim+eng'])
            self.assertEqual(options['input'], image)
            self.assertEqual(options['timeout'], 20)
            self.assertTrue(options['capture_output'] and options['check'])
            self.assertFalse(options.get('shell'))

    def test_disabled_invalid_config_and_damage_do_not_launch(self, run):
        for change in [dict(enabled=False), dict(executable='relative'), dict(language='--help'),
                       dict(language='../../other'), dict(timeout_seconds=0)]:
            with self.assertRaises(ValueError):
                recognize(picture(), self.config | change)
        with self.assertRaises(ValueError):
            recognize(b'invalid', self.config)
        run.assert_not_called()

    def test_timeout_and_launch_errors_are_redacted(self, run):
        for exc in [subprocess.TimeoutExpired('secret', 20), FileNotFoundError('secret'),
                    subprocess.CalledProcessError(1, 'secret', stderr=b'secret')]:
            run.side_effect = exc
            with self.assertRaisesRegex(ValueError, 'OCR') as caught:
                recognize(picture(), self.config)
            self.assertNotIn('secret', str(caught.exception))
        self.assertEqual(run.call_count, 3)

    def test_blank_invalid_and_partial_results_are_not_offered(self, run):
        for stdout, stderr in [(b'  \n', b''), (b'\x81', b''), (b'ABC', b'Failed loading language chi_sim')]:
            run.return_value = subprocess.CompletedProcess([], 0, stdout, stderr)
            with self.assertRaisesRegex(ValueError, 'OCR'):
                recognize(picture(), self.config)
