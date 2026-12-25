#pragma once

// Structured frame classification.
//
// This is the replacement for the Python prototype's human-oriented
// describe()/fmt() helpers. The core returns data and labels; applications
// decide how to print them.

#include "xboom/atlas.hpp"
#include "xboom/frame.hpp"

#include <optional>
#include <string_view>

namespace xboom {

enum class FrameKind : Byte {
  Unknown,
  Keepalive,
  KeepaliveReply,
  Query,
  QueryReply,
  AppConnect,
  AppConnectAck,
  PlayRequest,
  PauseRequest,
  StopRequest,
  Transport,
  Volume,
  VolumeReport,
  StateBlock,
  Equalizer,
  EqualizerReport,
  Lighting,
  LightingReport,
  Mood,
  MoodReport,
  DualPlay,
  Settings,
  SleepTimer,
  OneTouch,
  Karaoke,
  Usb,
  Firmware,
  DeviceInfo,
  Handshake,
  Other,
};

struct FrameClassification {
  Direction direction = Direction::Outbound;
  FrameKind kind = FrameKind::Unknown;
  std::string_view label;
  const CommandInfo* outbound = nullptr;
  const InboundInfo* inbound = nullptr;
  std::optional<Byte> subtype;
};

FrameClassification classify(const Frame& frame, Direction direction) noexcept;

} // namespace xboom
