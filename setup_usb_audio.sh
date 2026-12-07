#!/bin/bash
echo "========================================="
echo "  USB Audio Device Setup Script"
echo "========================================="

echo ""
echo "Checking USB audio devices..."
cat /proc/asound/cards 2>/dev/null | grep -A 1 "USB-Audio"

echo ""
echo "Loading USB microphone (input)..."
pactl load-module module-alsa-source device=hw:2,0 source_name=usb_mic 2>/dev/null

echo ""
echo "Loading USB speaker (output)..."
pactl load-module module-alsa-sink device=hw:2,0 sink_name=usb_speaker 2>/dev/null

echo ""
echo "Setting USB microphone as default input..."
pactl set-default-source usb_mic 2>/dev/null

echo ""
echo "Setting USB speaker as default output..."
pactl set-default-sink usb_speaker 2>/dev/null

echo ""
echo "Setting volume to 100%..."
pactl set-sink-volume usb_speaker 100% 2>/dev/null

echo ""
echo "Current audio sources (input):"
pactl list sources short 2>/dev/null

echo ""
echo "Current audio sinks (output):"
pactl list sinks short 2>/dev/null

echo ""
echo "========================================="
echo "  USB Audio device is ready!"
echo "  Input: usb_mic (default)"
echo "  Output: usb_speaker (default)"
echo "========================================="
