/*
 * STM32F103（medium density，128 KB Flash / 20 KB SRAM）内存布局。
 *
 * 该文件不参与任何固件链接，仅供 tool/memory.py 解析 MEMORY 区域，
 * 为 classify()/regions 提供地址归属。当前 ST-Link 连接的目标是 F103，
 * 与仓库主体的 STM32H743 固件无关。
 */
MEMORY
{
  FLASH (rx)  : ORIGIN = 0x08000000, LENGTH = 128K
  RAM   (xrw) : ORIGIN = 0x20000000, LENGTH = 20K
}
