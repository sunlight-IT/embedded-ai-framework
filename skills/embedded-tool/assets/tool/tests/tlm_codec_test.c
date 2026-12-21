/*
 * Host test for the `#TLM` encoder: builds the reference vector from
 * tool/tlm/tests/vectors/minimal.hex and compares the emitted line byte for
 * byte.  Build and run with:
 *
 *   gcc -std=c11 -Wall -Wextra -I Usr/component \
 *       -o build/tlm_codec_test tool/tests/tlm_codec_test.c \
 *       Usr/component/tlm_codec.c Usr/component/crc16.c
 *   ./build/tlm_codec_test
 */

#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "crc16.h"
#include "tlm_codec.h"
#include "tlm_protocol.h"

static const char kExpectedMinimal[] =
    "#TLM,33,0101010064000000E803431400E8032003C800E803C0EB12000300000000000000"
    "*8F1E\r\n";

static int failures;

static void check(int condition, const char *what)
{
  if (!condition)
  {
    printf("FAIL %s\n", what);
    failures++;
  }
}

static void testCrcReference(void)
{
  const uint8_t text[] = "123456789";

  check(crc16Calculate(text, 9u, &crc16CcittFalseConfig) == 0x29B1u,
        "crc16 ccitt-false check value 0x29B1");
  check(tlmCrc(text, 9u) == 0x29B1u, "tlmCrc matches crc16 module");
}

static void testMinimalVector(void)
{
  uint8_t payload[TLM_PAYLOAD_LEN];
  char line[TLM_LINE_MAX];
  TlmWriter writer;
  uint16_t offset;
  int length;

  tlmWriterInit(&writer, payload, (uint16_t)sizeof(payload));
  tlmPutHeader(&writer, 1u, 1u, 100u, 1000u);

  offset = tlmOpenBlock(&writer, TLM_BLOCK_ID_CPU);
  tlmPutU16(&writer, 1000u);  /* windowMs */
  tlmPutU16(&writer, 800u);   /* threadMs */
  tlmPutU16(&writer, 200u);   /* irqMs    */
  tlmPutU16(&writer, 1000u);  /* dwtMs    */
  tlmPutU32(&writer, 1240000u);
  tlmPutU16(&writer, 3u);
  tlmPutU8(&writer, 0u);      /* tagCount  */
  tlmPutU8(&writer, 0u);      /* slotCount */
  tlmPutU16(&writer, 0u);     /* tlmDrop   */
  tlmPutU16(&writer, 0u);     /* reserved  */
  tlmCloseBlock(&writer, offset);

  check(tlmWriterOk(&writer), "writer reports no overflow");
  check(writer.len == 33u, "minimal payload is 33 bytes");
  check(payload[10] == TLM_BLOCK_ID_CPU, "block id 'C'");
  check(payload[11] == 20u && payload[12] == 0u, "block length 20 patched");

  length = tlmFormatLine(payload, writer.len, line, (uint16_t)sizeof(line));
  check(length == (int)strlen(kExpectedMinimal), "line length matches");
  check(strcmp(line, kExpectedMinimal) == 0, "line matches the Python vector");
  if (strcmp(line, kExpectedMinimal) != 0)
  {
    printf("  got: %s\n  exp: %s\n", line, kExpectedMinimal);
  }
}

static void testOverflowIsDetected(void)
{
  uint8_t small[8];
  char line[32];
  TlmWriter writer;

  tlmWriterInit(&writer, small, (uint16_t)sizeof(small));
  tlmPutU32(&writer, 0x11223344u);
  tlmPutU32(&writer, 0x55667788u);
  check(tlmWriterOk(&writer), "8 bytes fit exactly");
  tlmPutU8(&writer, 0x99u);
  check(!tlmWriterOk(&writer), "ninth byte sets overflow");

  check(tlmFormatLine(small, 8u, line, (uint16_t)sizeof(line)) < 0,
        "line buffer too small is rejected");
}

static void testRecordLength(void)
{
  uint8_t payload[64];
  TlmWriter writer;
  uint16_t offset;

  tlmWriterInit(&writer, payload, (uint16_t)sizeof(payload));
  offset = tlmOpenRecord(&writer, 0x07u);
  tlmPutU16(&writer, 0x1234u);
  tlmPutU16(&writer, 0x5678u);
  tlmCloseRecord(&writer, offset);
  check(tlmWriterOk(&writer), "record writer ok");
  check(payload[0] == 0x07u, "record id");
  check(payload[1] == 4u, "record length 4");
  check(payload[2] == 0x34u && payload[3] == 0x12u, "little-endian u16");
}

static void testFullSizeLine(void)
{
  uint8_t payload[TLM_PAYLOAD_LEN];
  char line[TLM_LINE_MAX];
  int length;

  memset(payload, 0, sizeof(payload));
  payload[0] = TLM_VERSION;

  /* 5 prefix + 3 digits + 1 comma + 1124 hex + 1 star + 4 crc + 2 crlf */
  length = tlmFormatLine(payload, (uint16_t)sizeof(payload), line,
                         (uint16_t)sizeof(line));
  check(length == 1140, "full payload formats to 1140 chars");
  check(line[length - 2] == '\r' && line[length - 1] == '\n',
        "line ends with CRLF");
  check(line[length] == '\0', "line is NUL terminated");
  check((size_t)length + 1u <= sizeof(line), "line buffer holds the whole line");
}

static void testNibble(void)
{
  check(tlmHexNibble('0') == 0, "nibble 0");
  check(tlmHexNibble('A') == 10, "nibble A");
  check(tlmHexNibble('f') == 15, "nibble f");
  check(tlmHexNibble('g') == -1, "nibble g rejected");
}

int main(void)
{
  testCrcReference();
  testMinimalVector();
  testOverflowIsDetected();
  testRecordLength();
  testFullSizeLine();
  testNibble();

  if (failures != 0)
  {
    printf("%d check(s) failed\n", failures);
    return 1;
  }
  printf("tlm_codec_test: all checks passed\n");
  return 0;
}
