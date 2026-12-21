import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_dma_layout


class DmaLayoutTests(unittest.TestCase):
    def test_renamed_uart_buffers_are_required_and_checked(self):
        symbols = {
            "uartDmaBuf": (0x300224C0, 0x4800),
            "lpuartDmaBuf": (0x38000000, 0x800),
            "__dma_nocache_start__": (0x30020000, 0),
            "__dma_nocache_end__": (0x30026CC0, 0),
            "_SEGGER_RTT": (0x30021000, 0xA8),
            "_acUpBuffer": (0x30021100, 0x100),
            "_acDownBuffer": (0x30021200, 0x100),
            "cmb_rtt_buffer": (0x30020000, 0x800),
        }
        with tempfile.NamedTemporaryFile() as elf, mock.patch.object(sys, "argv", ["check_dma_layout.py", "--elf", elf.name]), mock.patch.object(check_dma_layout.shutil, "which", return_value="nm"), mock.patch.object(check_dma_layout, "read_symbols", return_value=symbols), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check_dma_layout.main(), 0)
            symbols["uartDmaBuf"] = (0x24000000, 0x4800)
            self.assertEqual(check_dma_layout.main(), 1)
            del symbols["lpuartDmaBuf"]
            self.assertEqual(check_dma_layout.main(), 1)


if __name__ == "__main__":
    unittest.main()
