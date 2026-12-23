// CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, xorout 0x0000.
// Check value: crc16_ccitt("123456789", 9) == 0x29B1.
// Used for accidental-corruption detection only (NOT security).
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace s7 {

// 'init' lets you continue a running CRC: crc16_ccitt(b, nb, crc16_ccitt(a, na)).
uint16_t crc16_ccitt(const uint8_t* data, size_t len, uint16_t init = 0xFFFF);

}  // namespace s7
