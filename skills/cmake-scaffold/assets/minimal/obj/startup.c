#include <stdint.h>

extern int main(void);
extern uint32_t _estack;
extern uint32_t _sidata;
extern uint32_t _sdata;
extern uint32_t _edata;
extern uint32_t _sbss;
extern uint32_t _ebss;

void Reset_Handler(void);

static void Default_Handler(void)
{
  for (;;)
  {
  }
}

__attribute__((section(".isr_vector"), used))
const void *const gVectorTable[] = {
    (const void *)&_estack,
    (const void *)Reset_Handler,
    (const void *)Default_Handler,
    (const void *)Default_Handler,
    (const void *)Default_Handler,
    (const void *)Default_Handler,
    (const void *)Default_Handler,
    (const void *)Default_Handler,
    (const void *)0,
    (const void *)0,
    (const void *)0,
    (const void *)0,
    (const void *)0,
    (const void *)0,
    (const void *)0,
    (const void *)0,
};

void Reset_Handler(void)
{
  uint32_t *source = &_sidata;
  uint32_t *destination = &_sdata;
  while (destination < &_edata)
  {
    *destination++ = *source++;
  }
  destination = &_sbss;
  while (destination < &_ebss)
  {
    *destination++ = 0u;
  }
  (void)main();
  for (;;)
  {
  }
}
