"""Tagged TTS turn markers must close the browser stream, not appear as text."""

import unittest
from types import SimpleNamespace

from med_agent.web_ui_node import WebUINode


class WebStreamTurnEndTests(unittest.TestCase):
    def test_tagged_end_marker_is_not_displayed(self):
        emitted = []
        telemetry = []
        fake = SimpleNamespace(
            _stream_active=False,
            telemetry=SimpleNamespace(emit=lambda *args, **kwargs: telemetry.append((args, kwargs))),
            emit_private=lambda *args: emitted.append(args),
        )
        WebUINode._on_stream_chunk(fake, SimpleNamespace(data='您好，请稍等。'))
        WebUINode._on_stream_chunk(fake, SimpleNamespace(data='__STREAM_END__:turn123'))
        self.assertFalse(fake._stream_active)
        self.assertEqual(emitted, [
            ('stream_chunk', {'text': '您好，请稍等。'}),
            ('stream_end',),
        ])


if __name__ == '__main__':
    unittest.main()
