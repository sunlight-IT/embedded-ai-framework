#include <stdint.h>

volatile uint32_t gBootCounter;

int main(void)
{
  for (;;)
  {
    gBootCounter++;
  }
}
