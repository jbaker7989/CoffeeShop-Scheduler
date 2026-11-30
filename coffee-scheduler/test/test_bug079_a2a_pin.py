"""Guard the A2A response type required by the scheduler transport."""

import unittest
from importlib.util import find_spec


class A2APinTests(unittest.TestCase):
    # spec: F7.ac1 — The runtime's A2A 0.3 JSON-RPC skill needs this response type.
    # spec: BUG-079.ac2
    @unittest.skipUnless(find_spec("a2a"), "optional a2a-sdk is not installed")
    def test_send_message_success_response_is_importable(self):
        try:
            from a2a.types import SendMessageSuccessResponse
        except ImportError as exc:
            self.fail(f"{exc}. Reinstall a2a-sdk[http-server] from requirements.txt.")

        self.assertIsNotNone(SendMessageSuccessResponse)


if __name__ == "__main__":
    unittest.main()
