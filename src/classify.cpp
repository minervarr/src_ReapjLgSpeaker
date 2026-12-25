#include "xboom/classify.hpp"

#include <optional>
#include <string_view>

namespace xboom {
namespace {

bool is_known_fixed_major(Byte major) noexcept {
  switch (major) {
  case 0x00:
  case 0x0C:
  case 0x0D:
  case 0x0E:
  case 0x41:
    return true;
  default:
    return false;
  }
}

FrameKind kind_for_feature(std::string_view feature) noexcept {
  if (feature == "playback") {
    return FrameKind::Transport;
  }
  if (feature == "volume") {
    return FrameKind::Volume;
  }
  if (feature == "equalizer") {
    return FrameKind::Equalizer;
  }
  if (feature == "lighting" || feature == "dot animation" ||
      feature == "woofer lighting" || feature == "ultragear") {
    return FrameKind::Lighting;
  }
  if (feature == "sound mode") {
    return FrameKind::Mood;
  }
  if (feature == "dual play / twin mode") {
    return FrameKind::DualPlay;
  }
  if (feature == "settings" || feature == "usb input") {
    return FrameKind::Settings;
  }
  if (feature == "sleep timer") {
    return FrameKind::SleepTimer;
  }
  if (feature == "one-touch") {
    return FrameKind::OneTouch;
  }
  if (feature == "karaoke") {
    return FrameKind::Karaoke;
  }
  if (feature == "usb browser") {
    return FrameKind::Usb;
  }
  if (feature == "firmware") {
    return FrameKind::Firmware;
  }
  if (feature == "device info") {
    return FrameKind::DeviceInfo;
  }
  if (feature == "handshake") {
    return FrameKind::Handshake;
  }
  if (feature == "status") {
    return FrameKind::StateBlock;
  }
  return FrameKind::Other;
}

FrameKind kind_for_inbound(Byte cmd) noexcept {
  switch (cmd) {
  case 0x02:
    return FrameKind::VolumeReport;
  case 0x03:
    return FrameKind::StateBlock;
  case 0x0A:
    return FrameKind::PlayRequest;
  case 0x0B:
    return FrameKind::PauseRequest;
  case 0x0C:
    return FrameKind::StopRequest;
  case 0x14:
    return FrameKind::AppConnect;
  case 0x16:
    return FrameKind::QueryReply;
  case 0x1F:
  case 0x67:
    return FrameKind::EqualizerReport;
  case 0x48:
    return FrameKind::DualPlay;
  case 0x49:
    return FrameKind::LightingReport;
  case 0x69:
    return FrameKind::MoodReport;
  case 0x06:
  case 0x08:
  case 0x20:
    return FrameKind::Handshake;
  default:
    return FrameKind::Other;
  }
}

} // namespace

FrameClassification classify(const Frame& frame, Direction direction) noexcept {
  FrameClassification result;
  result.direction = direction;

  if (direction == Direction::Inbound) {
    if (frame.cmd == 0x0B && frame.model == 0x00 && frame.payload.size() == 1 &&
        frame.payload[0] == 0x07) {
      result.kind = FrameKind::KeepaliveReply;
      result.label = "keepalive reply";
      return result;
    }

    result.inbound = find_inbound(frame.cmd);
    result.label = result.inbound != nullptr ? result.inbound->name : "";
    result.kind = kind_for_inbound(frame.cmd);
    if ((frame.cmd == 0x49 || frame.cmd == 0x69) && !frame.payload.empty()) {
      result.subtype = frame.payload[0];
    }
    return result;
  }

  // Outbound: fixed channels are unambiguous only when the model byte
  // matches one of the channels the app hardcodes. Otherwise the frame is a
  // device-major frame.
  if (is_known_fixed_major(frame.model)) {
    result.outbound = find_outbound(frame.cmd, frame.model);
  }
  if (result.outbound == nullptr) {
    result.outbound = find_outbound(frame.cmd, std::nullopt);
  }
  if (result.outbound == nullptr) {
    result.outbound = find_outbound_any(frame.cmd);
  }

  if (result.outbound != nullptr) {
    result.label = result.outbound->name;
    result.kind = kind_for_feature(result.outbound->feature);
  }

  if (frame.cmd == 0x0B && frame.model == 0x00 && frame.payload.empty()) {
    result.kind = FrameKind::Keepalive;
  } else if (frame.cmd == 0x16 && frame.model == 0x00) {
    result.kind = FrameKind::Query;
  } else if (frame.cmd == 0x14 && frame.model == 0x00) {
    result.kind = FrameKind::AppConnectAck;
  } else if (frame.cmd == 0x02) {
    result.kind = FrameKind::Volume;
  } else if (frame.cmd == 0x03) {
    result.kind = FrameKind::StateBlock;
  } else if (frame.cmd == 0x49 || frame.cmd == 0x69) {
    if (!frame.payload.empty()) {
      result.subtype = frame.payload[0];
    }
  }
  return result;
}

} // namespace xboom
