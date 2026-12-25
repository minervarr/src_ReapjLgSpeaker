#pragma once

// Protocol session state.
//
// Session is a passive state machine: it never owns a socket, never starts a
// thread and never sleeps. Callers feed received bytes and ask for time-based
// frames (the keepalive). SessionRunner is the optional convenience layer
// that owns a transport and drives these methods in the background.
//
// Session is internally synchronized. All public methods are safe to call
// from multiple threads; derived state is obtained with snapshot().

#include "xboom/frame.hpp"
#include "xboom/types.hpp"

#include <chrono>
#include <cstdint>
#include <map>
#include <mutex>
#include <optional>
#include <utility>
#include <vector>

namespace xboom {

inline constexpr Byte kDefaultModel = 7;
inline constexpr Byte kDefaultVolumeState = 0x1E;
inline constexpr int kDefaultVolumeMax = 30;
inline constexpr std::chrono::milliseconds kDefaultKeepaliveInterval{3000};
inline constexpr std::chrono::milliseconds kDefaultAuthAckInterval{5000};

struct SessionConfig {
  Byte model = kDefaultModel;
  Byte volume_state = kDefaultVolumeState;
  int volume_max = kDefaultVolumeMax;
  std::chrono::milliseconds keepalive_interval = kDefaultKeepaliveInterval;
  std::chrono::milliseconds auth_ack_interval = kDefaultAuthAckInterval;
  bool keepalive_enabled = true;
  bool auth_ack_enabled = true;
};

struct SessionState {
  struct JellybeanState {
    Byte speed = 0;
    Byte beat = 0;
    Byte color = 0;
  };

  Byte model = kDefaultModel;
  Byte volume_state = kDefaultVolumeState;
  int volume_max = kDefaultVolumeMax;

  std::optional<Byte> peer_id;
  std::optional<std::pair<Byte, Byte>> firmware;

  // Raw blocks are kept whenever the prototype did not decode every field.
  // Do not invent meanings for unknown bytes.
  std::optional<std::vector<Byte>> state_block;
  std::optional<std::vector<Byte>> eq_block;
  std::optional<Byte> eq_preset;
  std::optional<std::vector<Byte>> dual_play_block;

  std::map<Byte, std::vector<Byte>> lighting_blocks;
  std::optional<Byte> lighting_theme;
  std::optional<Byte> lighting_mood;
  std::optional<std::vector<Byte>> lighting_supported;
  std::map<Byte, std::vector<Byte>> lighting_colors;
  std::optional<JellybeanState> lighting_jellybean;
  std::optional<bool> mood_supported;
  std::optional<std::vector<Byte>> mood_list;

  std::optional<int> last_volume;
  std::optional<int> reported_volume;

  std::uint64_t rx_count = 0;
  std::uint64_t tx_count = 0;
  std::optional<Frame> last_frame;
};

struct IngestResult {
  // Every parsed frame, including frames with a bad checksum.
  std::vector<Frame> frames;
  // Frames the caller should send now (currently the App Connect ack).
  std::vector<Frame> automatic_outbound;
};

class Session {
public:
  explicit Session(SessionConfig config = {});

  Session(const Session&) = delete;
  Session& operator=(const Session&) = delete;
  Session(Session&&) = delete;
  Session& operator=(Session&&) = delete;

  SessionState snapshot() const;
  SessionConfig config() const;

  // Parses bytes and updates learned state. Bad-checksum frames are returned
  // in `frames` but are never used for learning or automatic actions.
  IngestResult ingest(ByteSpan bytes, Clock::time_point now);

  // Returns a keepalive frame when one is due. The first call is immediate,
  // matching the app's connection-time behaviour.
  std::optional<Frame> poll(Clock::time_point now);

  Frame build_volume(int level) const;

  // Generic builder. `fixed_major` selects a hardcoded channel; std::nullopt
  // uses the learned device major.
  Frame build_command(Byte cmd, ByteSpan payload = {},
                      std::optional<Byte> fixed_major = std::nullopt) const;

  Frame build_query_controller() const;
  Frame build_query_device() const;
  Frame build_state_query() const;
  Frame build_eq_status_query() const;
  Frame build_dual_play_query() const;

  // The query sequence the official app sends at connection time.
  std::vector<Frame> build_full_query() const;

  // Call after a frame has been handed to the transport. Counts tx and
  // updates last_volume from a valid 0x02 frame.
  void note_sent(const Frame& frame);

  // Uses last_volume, then reported_volume. Returns std::nullopt when the
  // model has not reported a level yet; the caller must not invent one.
  std::optional<int> next_volume_step(int delta) const;

private:
  void learn(const Frame& frame);

  mutable std::mutex mutex_;
  SessionConfig config_;
  SessionState state_;
  FrameParser parser_;
  std::optional<Clock::time_point> last_keepalive_;
  std::optional<Clock::time_point> last_auth_ack_;
};

} // namespace xboom
