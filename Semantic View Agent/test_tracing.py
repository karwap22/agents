import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tracing


class TraceTests(unittest.TestCase):
    def test_trace_creates_missing_log_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            trace_file = Path(directory) / "Logs" / "trace.jsonl"
            with patch.object(tracing, "TRACE_FILE", trace_file), patch.object(tracing, "enabled", True), \
                    patch("builtins.print"):
                tracing.trace("agent_started", source="test")

            event = json.loads(trace_file.read_text())
            self.assertEqual(event["step"], "agent_started")
            self.assertEqual(event["source"], "test")


if __name__ == "__main__":
    unittest.main()
