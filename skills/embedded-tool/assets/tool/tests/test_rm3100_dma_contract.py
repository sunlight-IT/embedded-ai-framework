from pathlib import Path
import unittest


ROOT = Path(__file__).parents[2]


class Rm3100DmaContractTest(unittest.TestCase):
  def test_rm3100_uses_full_duplex_dma_after_drdy(self):
    source = (ROOT / "Usr/driver/rm3100.c").read_text(encoding="utf-8")
    get_data = source.split("void Rm3100GetData(void)", 1)[1].split(
        "unsigned short RM3100RxNum", 1
    )[0]

    self.assertIn("SpiDmaTxRx(RM3100_SPI_PORT", get_data)
    self.assertNotIn("SpiPollTxRx(RM3100_SPI_PORT", get_data)


  def test_spi2_dma_tx_direction_and_irq_vectors_are_connected(self):
    source = (ROOT / "Usr/driver/spi_driver.c").read_text(encoding="utf-8")

    self.assertIn("dma_tx->Init.Direction = DMA_MEMORY_TO_PERIPH", source)
    self.assertTrue(
        "HAL_DMA_IRQHandler(&hdma_spi_rx[SPI_PORT2]);" in source
        and "HAL_DMA_IRQHandler(&hdma_spi_tx[SPI_PORT2]);" in source
    )


  def test_spi2_callbacks_dispatch_rm3100_completion_and_error(self):
    source = (ROOT / "Usr/driver/iim42653.c").read_text(encoding="utf-8")

    self.assertIn("Rm3100DmaComplete();", source)
    self.assertIn("Rm3100DmaError();", source)

  def test_iim_dma_start_failure_releases_spi_busy(self):
    source = (ROOT / "Usr/driver/iim42653.c").read_text(encoding="utf-8")
    u36_get_data = source.split("void IIM_U36_GetData(void)", 1)[1].split(
        "void IIM_U33_GetData(void)", 1
    )[0]
    u33_get_data = source.split("void IIM_U33_GetData(void)", 1)[1].split(
        "uint8_t IIM42653Test", 1
    )[0]

    self.assertIn("HAL_StatusTypeDef status", u36_get_data)
    self.assertIn("status = SpiDmaTxRx", u36_get_data)
    self.assertIn("SPI_Busy = false", u36_get_data)
    self.assertIn("HAL_StatusTypeDef status", u33_get_data)
    self.assertIn("status = SpiDmaTxRx", u33_get_data)
    self.assertIn("SPI_Busy = false", u33_get_data)

  def test_iim_dma_has_foreground_timeout_recovery(self):
    source = (ROOT / "Usr/driver/iim42653.c").read_text(encoding="utf-8")
    spi_source = (ROOT / "Usr/driver/spi_driver.c").read_text(encoding="utf-8")

    self.assertIn("IIM42653DmaPoll", source)
    self.assertIn("SpiDmaAbort(SPI_PORT6)", source)
    self.assertIn("return HAL_SPI_Abort(&spi_handle[port]);", spi_source)
    self.assertIn("IIM42653DmaPoll();", (ROOT / "Usr/core.c").read_text(encoding="utf-8"))


if __name__ == "__main__":
  unittest.main()
