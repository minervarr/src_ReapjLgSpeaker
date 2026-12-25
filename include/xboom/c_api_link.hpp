#ifndef XBOOM_C_API_LINK_HPP
#define XBOOM_C_API_LINK_HPP

// Platform-facing half of the C API. A platform repository (Linux RFCOMM,
// Android BluetoothSocket, Windows Winsock) opens the byte link, wraps it in an
// ITransport and hands it to the client with attach_link(). The core owns
// everything after that: session, runner, event queue, risk filter.

#include "xboom/c_api.h"
#include "xboom/transport.hpp"
#include "xboom/types.hpp"

#include <cstdint>
#include <memory>
#include <vector>

namespace xboom::capi {

struct LinkParams {
  uint8_t model = 0;         // 0 keeps the core default
  uint8_t volume_state = 0;  // 0 keeps the core default
  int32_t volume_max = 0;    // 0 keeps the core default
  int32_t keepalive_ms = 0;  // 0 keeps the core default
  int32_t channel = 0;       // informational: link channel reported to the UI
};

// Starts the runner over `transport`, replays `initial_bytes` (probe bytes read
// while the link was being opened) and sends the read-only full query.
// Returns XB_OK or an xb_error_code; on failure the transport is closed.
int32_t attach_link(xb_client* client, std::unique_ptr<ITransport> transport,
                    const std::vector<Byte>& initial_bytes,
                    const LinkParams& params, xb_error* out_error);

// Fills an xb_error (no-op when out_error is null).
void report_error(xb_error* out_error, int32_t code, const char* message,
                  int system_error = 0);

} // namespace xboom::capi

#endif
