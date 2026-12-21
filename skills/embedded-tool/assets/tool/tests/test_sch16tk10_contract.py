import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class Sch16tk10ContractTest(unittest.TestCase):
    def test_driver_uses_fixed_48_bit_full_duplex_frames(self):
        source = (ROOT / "Usr/driver/sch16tk10.c").read_text(encoding="utf-8")
        header = (ROOT / "Usr/driver/sch16tk10.h").read_text(encoding="utf-8")
        self.assertIn("SCH16TK10_FRAME_LEN 6u", header)
        self.assertIn("SpiDmaTxRx(SCH16TK10_PORT", source)
        self.assertIn("CRC8", source)
        self.assertIn("SCH16TK10_FRAME_LEN", source)
        self.assertIn("address << 10", source)
        self.assertIn("frame >> 33", source)
        self.assertIn("0x3)<<2", header)

    def test_driver_keeps_dma_completion_and_error_paths_independent(self):
        source = (ROOT / "Usr/driver/sch16tk10.c").read_text(encoding="utf-8")
        self.assertIn("Sch16tk10DmaComplete", source)
        self.assertIn("Sch16tk10DmaError", source)
        callback_source = (ROOT / "Usr/driver/iim42653.c").read_text(encoding="utf-8")
        self.assertIn("HAL_SPI_TxRxCpltCallback", callback_source)
        self.assertIn("HAL_SPI_ErrorCallback", callback_source)
        self.assertIn("SCH16TK10_Busy = false", source)

    def test_spi1_has_tx_and_rx_dma_with_distinct_irq_handlers(self):
        source = (ROOT / "Usr/driver/spi_driver.c").read_text(encoding="utf-8")
        spi1 = source.split("if (handle->Instance == SPI1)", 1)[1].split(
            "}else if (handle->Instance == SPI2)", 1
        )[0]
        self.assertIn("DMA_REQUEST_SPI1_RX", spi1)
        self.assertIn("DMA_REQUEST_SPI1_TX", spi1)
        self.assertIn("DMA2_Stream0", spi1)
        self.assertIn("DMA2_Stream7", spi1)
        self.assertIn("HAL_DMA_IRQHandler(&hdma_spi_rx[SPI_PORT1]);", source)
        self.assertIn("HAL_DMA_IRQHandler(&hdma_spi_tx[SPI_PORT1]);", source)

    def test_driver_is_included_in_build_and_application(self):
        cmake = (ROOT / "cmake/Usr/CMakeLists.txt").read_text(encoding="utf-8")
        core = (ROOT / "Usr/core.c").read_text(encoding="utf-8")
        self.assertIn("${Usr_Root}/driver/sch16tk10.c", cmake)
        self.assertIn('#include "sch16tk10.h"', core)
        self.assertIn("Scht16k10_Init();", core)

    def test_driver_controls_extresn_and_follows_startup_delays(self):
        header = (ROOT / "Usr/driver/sch16tk10.h").read_text(encoding="utf-8")
        source = (ROOT / "Usr/driver/sch16tk10.c").read_text(encoding="utf-8")
        self.assertIn("SCH16TK10_RESET_PORT GPIOE", header)
        self.assertIn("SCH16TK10_RESET_PIN GPIO_PIN_14", header)
        self.assertIn("HAL_GPIO_Init(SCH16TK10_RESET_PORT", source)
        self.assertIn("HAL_GPIO_WritePin(SCH16TK10_RESET_PORT, SCH16TK10_RESET_PIN, GPIO_PIN_RESET)", source)
        self.assertIn("HAL_GPIO_WritePin(SCH16TK10_RESET_PORT, SCH16TK10_RESET_PIN, GPIO_PIN_SET)", source)
        self.assertIn("HAL_Delay(1u)", source)
        self.assertIn("HAL_Delay(32u)", source)
        self.assertIn("HAL_Delay(215u)", source)
        self.assertIn("HAL_Delay(3u)", source)

    def test_dma_timeout_uses_an_atomic_tick_snapshot(self):
        source = (ROOT / "Usr/driver/sch16tk10.c").read_text(encoding="utf-8")
        self.assertIn("__get_PRIMASK()", source)
        self.assertIn("__disable_irq()", source)
        self.assertIn("__set_PRIMASK(primask)", source)
        self.assertIn("sch16tk10_start_tick_snapshot", source)
        self.assertIn("sch16tk10_tick_snapshot", source)
        self.assertIn("sch16tk10_dma_aborting = true", source)
        self.assertIn("|| sch16tk10_dma_aborting", source)
        self.assertIn("sch16tk10_dma_aborting = false", source)

    def test_dma_start_tick_is_recorded_before_starting_dma(self):
        source = (ROOT / "Usr/driver/sch16tk10.c").read_text(encoding="utf-8")
        start_tick_index = source.index("sch16tk10_dma_start_tick = HAL_GetTick();")
        dma_start_index = source.index("status = SpiDmaTxRx(SCH16TK10_PORT")
        self.assertLess(start_tick_index, dma_start_index)

    def test_busy_dry_event_is_latched_until_dma_round_completes(self):
        source = (ROOT / "Usr/driver/sch16tk10.c").read_text(encoding="utf-8")
        self.assertIn("sch16tk10_dry_pending", source)
        self.assertIn("sch16tk10_dry_pending = true", source)
        self.assertIn("sch16tk10_dry_pending ||", source)

    def test_counter_increments_when_a_complete_round_is_committed(self):
        source = (ROOT / "Usr/driver/sch16tk10.c").read_text(encoding="utf-8")
        start = source.index("void Sch16tk10DmaComplete")
        commit = source.index("/* 一轮 8 帧收满，提交一个完整样本 */", start)
        increment = source.index("scht16t.counter++;", commit)
        self.assertLess(commit, increment)


if __name__ == "__main__":
    unittest.main()
