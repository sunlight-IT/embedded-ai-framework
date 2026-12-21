#include <assert.h>
#include <stdint.h>
#include <stdio.h>

#include "usr_spi_dma_policy.h"
#include "../../Usr/board_support/H743/usr_spi_dma_policy.c"

int main(void)
{
  static const struct
  {
    uintptr_t address;
    uint16_t length;
    bool receive;
    bool valid;
  } cases[] = {
      /* AXI SRAM is cacheable and must never be handed to DMA. */
      {0x24000000u, 1u, true, false},
      {0x24000000u, 1u, false, false},
      {0x2407ffffu, 2u, true, false},
      {0x24080000u, 1u, false, false},
      /* D2: .sram123_data / .dma_nocache / .nvram_dma_section. */
      {0x30000000u, 32u, true, true},
      {0x30000100u, 0xc0u, true, true},
      {0x30020000u, 0x4800u, true, true},
      /* The real uart_dma_buf sits at 0x300224C0 for 0x4800 bytes (Debug and
       * Release).  Keep this in sync with `python tool/check_dma_layout.py`. */
      {0x300224c0u, 0x4800u, true, true},
      {0x30026cc0u, 1u, true, true},
      {0x30026cc0u, 2u, false, true},
      {0x30047ffeu, 2u, true, true},
      {0x30047fffu, 2u, false, false},
      {0x30048000u, 1u, true, false},
      /* D3/SRAM4: .sram4_data and the CmBacktrace stack. */
      {0x38000000u, 32u, true, true},
      {0x3800ffffu, 1u, false, true},
      {0x3800ffffu, 2u, true, false},
      /* Flash is transmit-only: the cache never holds a modified copy. */
      {0x08000000u, 16u, false, true},
      {0x081fffffu, 1u, false, true},
      {0x081fffffu, 2u, false, false},
      {0x08000000u, 1u, true, false},
      /* DTCM, ITCM and unmapped space are unreachable for DMA1/2. */
      {0x20000000u, 32u, false, false},
      {0x00000000u, 1u, false, false},
      {0x24000000u, 0u, true, false},
      {UINTPTR_MAX - 1u, 4u, true, false},
  };

  for (uint32_t index = 0u;
       index < (sizeof(cases) / sizeof(cases[0])); index++)
  {
    assert(usr_spi_dma_buffer_valid((const void *)cases[index].address,
                                    cases[index].length,
                                    cases[index].receive) ==
           cases[index].valid);
  }
  puts("spi_dma_policy_test: PASS (non-cacheable DMA windows, no D-Cache gate)");
  return 0;
}
