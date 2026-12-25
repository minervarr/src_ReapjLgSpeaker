#include "xboom/session.hpp"

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <initializer_list>
#include <map>
#include <optional>
#include <stdexcept>
#include <utility>
#include <vector>

namespace xboom {

Session::Session(SessionConfig config) : config_(config), state_{} {
  if (config_.volume_max < 1 || config_.volume_max > 255) {
    throw std::invalid_argument("volume_max must be 1..255");
  }
  if (config_.keepalive_interval.count() < 0 ||
      config_.auth_ack_interval.count() < 0) {
    throw std::invalid_argument("session intervals must not be negative");
  }
  state_.model = config_.model;
  state_.volume_state = config_.volume_state;
  state_.volume_max = config_.volume_max;
}

SessionState Session::snapshot() const {
  std::lock_guard<std::mutex> lock(mutex_);
  return state_;
}

SessionConfig Session::config() const {
  std::lock_guard<std::mutex> lock(mutex_);
  return config_;
}

IngestResult Session::ingest(ByteSpan bytes, Clock::time_point now) {
  std::lock_guard<std::mutex> lock(mutex_);

  IngestResult result;
  result.frames = parser_.feed(bytes);

  for (const Frame& frame : result.frames) {
    ++state_.rx_count;
    state_.last_frame = frame;

    // Corruption must not become state. The frame is still reported so the
    // application can log or inspect it.
    if (!frame.checksum_ok) {
      continue;
    }

    learn(frame);

    if (config_.auth_ack_enabled && frame.cmd == 0x14 &&
        frame.payload.size() == 6) {
      const bool due = !last_auth_ack_.has_value() ||
                       (now - *last_auth_ack_) >= config_.auth_ack_interval;
      if (due) {
        last_auth_ack_ = now;
        std::vector<Byte> payload;
        payload.reserve(frame.payload.size() + 1);
        payload.push_back(0x01);
        payload.insert(payload.end(), frame.payload.begin(),
                       frame.payload.end());

        Frame ack;
        ack.model = 0x00;
        ack.cmd = 0x14;
        ack.payload = payload;
        ack.raw = build_frame(ack.model, ack.cmd, ack.payload);
        ack.checksum_ok = true;
        result.automatic_outbound.push_back(std::move(ack));
      }
    }
  }

  return result;
}

std::optional<Frame> Session::poll(Clock::time_point now) {
  std::lock_guard<std::mutex> lock(mutex_);
  if (!config_.keepalive_enabled) {
    return std::nullopt;
  }
  if (last_keepalive_.has_value() &&
      now - *last_keepalive_ < config_.keepalive_interval) {
    return std::nullopt;
  }
  last_keepalive_ = now;
  return make_keepalive_frame();
}

Frame Session::build_volume(int level) const {
  std::lock_guard<std::mutex> lock(mutex_);
  const int clamped = std::max(0, std::min(state_.volume_max, level));
  const std::vector<Byte> payload = {state_.volume_state,
                                     static_cast<Byte>(clamped)};
  return Frame{state_.model, 0x02, payload,
               build_frame(state_.model, 0x02, payload), true};
}

Frame Session::build_command(Byte cmd, ByteSpan payload,
                             std::optional<Byte> fixed_major) const {
  std::lock_guard<std::mutex> lock(mutex_);
  const Byte major = fixed_major.value_or(state_.model);
  std::vector<Byte> copy(payload.begin(), payload.end());
  return Frame{major, cmd, copy, build_frame(major, cmd, copy), true};
}

Frame Session::build_query_controller() const {
  return build_command(0x16, {}, 0x00);
}

Frame Session::build_query_device() const {
  return build_command(0x16, {}, 0x0D);
}

Frame Session::build_state_query() const {
  return build_command(0x03);
}

Frame Session::build_eq_status_query() const {
  const std::vector<Byte> payload = {0x00};
  return build_command(0x67, payload);
}

Frame Session::build_dual_play_query() const {
  return build_command(0x48);
}

std::vector<Frame> Session::build_full_query() const {
  std::lock_guard<std::mutex> lock(mutex_);
  std::vector<Frame> frames;
  frames.reserve(10);

  auto add = [&frames](Byte major, Byte cmd,
                       std::initializer_list<Byte> payload) {
    std::vector<Byte> bytes(payload);
    frames.push_back(
        Frame{major, cmd, bytes, build_frame(major, cmd, bytes), true});
  };

  add(0x00, 0x16, {});
  add(0x0D, 0x16, {});
  add(state_.model, 0x03, {});
  add(state_.model, 0x67, {0x00});
  add(state_.model, 0x48, {});
  add(state_.model, 0x49, {0x02});
  add(state_.model, 0x49, {0x05});
  add(state_.model, 0x49, {});
  add(state_.model, 0x69, {0x00});
  add(state_.model, 0x69, {0x02});
  return frames;
}

void Session::note_sent(const Frame& frame) {
  std::lock_guard<std::mutex> lock(mutex_);
  ++state_.tx_count;
  if (frame.checksum_ok && frame.cmd == 0x02 && frame.payload.size() >= 2) {
    state_.last_volume = frame.payload[1];
  }
}

std::optional<int> Session::next_volume_step(int delta) const {
  std::lock_guard<std::mutex> lock(mutex_);
  std::optional<int> baseline = state_.last_volume;
  if (!baseline.has_value()) {
    baseline = state_.reported_volume;
  }
  if (!baseline.has_value()) {
    return std::nullopt;
  }
  return std::max(0, std::min(state_.volume_max, *baseline + delta));
}

void Session::learn(const Frame& frame) {
  const std::vector<Byte>& payload = frame.payload;

  if (frame.cmd == 0x02 && !payload.empty()) {
    state_.volume_state = payload[0];
    if (payload.size() >= 2) {
      state_.reported_volume = payload[1];
      state_.last_volume = payload[1];
    }
    return;
  }

  if (frame.cmd == 0x67) {
    state_.eq_block = payload;
    return;
  }

  if (frame.cmd == 0x48) {
    state_.dual_play_block = payload;
    return;
  }

  if (frame.cmd == 0x49 && !payload.empty()) {
    const Byte subtype = payload[0];
    state_.lighting_blocks[subtype] = payload;

    if (subtype == 0 && payload.size() >= 2) {
      state_.lighting_theme = payload[1];
    } else if (subtype == 2 && payload.size() >= 2) {
      state_.lighting_supported =
          std::vector<Byte>(payload.begin() + 1, payload.end());
    } else if (subtype == 5) {
      std::map<Byte, std::vector<Byte>> found;
      std::size_t position = 1;
      while (position + 1 < payload.size()) {
        const Byte theme = payload[position];
        const std::size_t count = payload[position + 1];
        if (position + 2 + count > payload.size()) {
          break;
        }
        found[theme] = std::vector<Byte>(
            payload.begin() + static_cast<std::ptrdiff_t>(position + 2),
            payload.begin() +
                static_cast<std::ptrdiff_t>(position + 2 + count));
        position += 2 + count;
      }
      for (const auto& entry : found) {
        state_.lighting_colors[entry.first] = entry.second;
      }
    } else if (subtype == 7 && payload.size() >= 4) {
      state_.lighting_jellybean =
          SessionState::JellybeanState{payload[1], payload[2], payload[3]};
    }
    return;
  }

  if (frame.cmd == 0x69 && !payload.empty()) {
    const Byte subtype = payload[0];
    if (subtype == 0) {
      state_.mood_supported = true;
      if (payload.size() >= 2) {
        state_.lighting_mood = payload[1];
      }
    } else if (subtype == 2) {
      state_.mood_supported = true;
      state_.mood_list = std::vector<Byte>(payload.begin() + 1, payload.end());
    }
    return;
  }

  if (frame.cmd == 0x1F && payload.size() == 2 && payload[0] == 0x00) {
    state_.eq_preset = payload[1];
    return;
  }

  if (frame.cmd == 0x03) {
    state_.state_block = payload;
    // PL7 layout observed 2026-10-24: [ff, 00, state, volume, ...]. Gate on
    // the signature so another model's block is not misread.
    if (payload.size() >= 4 && payload[0] == 0xFF && payload[1] == 0x00) {
      state_.volume_state = payload[2];
      state_.reported_volume = payload[3];
      state_.last_volume = payload[3];
    }
    return;
  }

  // 0x0D/0x16 is the peer-id/firmware reply: [00, major, minor]. The
  // controller-channel query reply is a single [00] and must not match.
  if (frame.cmd == 0x16 && payload.size() >= 3 && payload[0] == 0x00) {
    state_.peer_id = frame.model;
    state_.firmware = std::make_pair(payload[1], payload[2]);
  }
}

} // namespace xboom
