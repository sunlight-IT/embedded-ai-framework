import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class Icp20100ContractTest(unittest.TestCase):
    def test_driver_uses_dma_spi_register_and_fifo_transactions(self):
        source = (ROOT / "Usr/driver/icp20100.c").read_text(encoding="utf-8")
        header = (ROOT / "Usr/driver/icp20100.h").read_text(encoding="utf-8")
        self.assertIn("SpiDmaTxRx(ICP_PORT", source)
        self.assertIn("SpiPollTxRx(ICP_PORT", source)
        register_read = source.split("static bool ICP20100_ReadReg", 1)[1].split(
            "static bool ICP20100_WriteReg", 1
        )[0]
        register_write = source.split("static bool ICP20100_WriteReg", 1)[1].split(
            "static bool ICP20100_WaitOtpReady", 1
        )[0]
        self.assertIn("SpiPollTxRx(ICP_PORT", register_read)
        self.assertIn("SpiPollTxRx(ICP_PORT", register_write)
        self.assertNotIn("ICP20100_StartDma", register_read)
        self.assertNotIn("ICP20100_StartDma", register_write)
        self.assertNotIn("ICP_TRANSFER_CLEAR_INT", source)
        self.assertIn("CMD_READ_RGE", header)
        self.assertIn("ICP_FIFO_BASE", source)
        self.assertIn("ICP_DEVICE_ID", source)
        self.assertIn("ICP_SPI_MODE", source)
        self.assertIn("ICP_INTERRUPT_MASK", source)
        self.assertIn("ICP_MODE_SELECT", source)
        self.assertIn("ICP_FIFO_CONFIG", source)
        self.assertIn("ICP_INTERRUPT_STATUS", source)
        self.assertIn("HAL_GPIO_ReadPin(ICP_INT_PORT, ICP_INT_PIN)", source)
        self.assertIn("ICP_FIFO_SAMPLE_COUNT", header)
        self.assertIn("ICP_FIFO_FRAME_LEN 26u", header)
        self.assertIn("ICP_FIFO_WMK_HIGH_INT", header)
        self.assertIn("ICP_INT_PIN GPIO_PIN_4", header)
        self.assertIn("ICP_FIFO_FRAME_LEN", header)
        self.assertNotIn("ICP_InterruptPending", source)
        self.assertNotIn("ICP20100_DiagnosticPoll", source)

    def test_driver_has_dma_completion_error_and_poll_paths(self):
        source = (ROOT / "Usr/driver/icp20100.c").read_text(encoding="utf-8")
        callback_source = (ROOT / "Usr/driver/iim42653.c").read_text(encoding="utf-8")
        self.assertIn("ICP20100_DmaComplete", source)
        self.assertIn("ICP20100_DmaError", source)
        self.assertIn("ICP20100_DmaPoll", source)
        self.assertIn("SPI3", callback_source)
        self.assertIn("ICP20100_DmaComplete();", callback_source)
        self.assertIn("ICP20100_DmaError();", callback_source)

    def test_spi3_has_tx_and_rx_dma_with_distinct_irq_handlers(self):
        source = (ROOT / "Usr/driver/spi_driver.c").read_text(encoding="utf-8")
        spi3 = source.split("}else if (handle->Instance == SPI3)", 1)[1].split(
            "}else if (handle->Instance == SPI4)", 1
        )[0]
        self.assertIn("DMA_REQUEST_SPI3_RX", spi3)
        self.assertIn("DMA_REQUEST_SPI3_TX", spi3)
        self.assertIn("DMA2_Stream2", spi3)
        self.assertIn("DMA2_Stream4", spi3)
        self.assertIn("HAL_DMA_IRQHandler(&hdma_spi_rx[SPI_PORT3]);", source)
        self.assertIn("HAL_DMA_IRQHandler(&hdma_spi_tx[SPI_PORT3]);", source)

    def test_driver_is_integrated_into_build_and_scheduler(self):
        cmake = (ROOT / "cmake/Usr/CMakeLists.txt").read_text(encoding="utf-8")
        core = (ROOT / "Usr/core.c").read_text(encoding="utf-8")
        header = (ROOT / "Usr/driver/icp20100.h").read_text(encoding="utf-8")
        self.assertIn("${Usr_Root}/driver/icp20100.c", cmake)
        self.assertIn('#include "icp20100.h"', core)
        self.assertIn("ICP20100_Init();", core)
        self.assertIn("GetICP20100RawData();", core)
        self.assertNotIn("ICP20100_DiagnosticPoll();", core)
        self.assertNotIn("void ICP20100_DiagnosticPoll(void);", header)


if __name__ == "__main__":
    unittest.main()
