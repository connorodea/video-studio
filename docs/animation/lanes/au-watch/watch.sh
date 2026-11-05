#!/bin/zsh
# Checks AnimationUnlimited jobs every 30 min; notifies; exits when all are done.
T=/Volumes/ToshibaODEA/lanes/au-run2/out
S=/Volumes/ToshibaODEA/lanes/au-toonz-server
A=/Volumes/ToshibaODEA/AnimationUnlimited-assets
while true; do
  mp4=$(find $T -name "*.mp4" -not -name "silent.mp4" 2>/dev/null | head -1)
  if [ -n "$mp4" ]; then tv="DONE"; elif ps -p 58553 >/dev/null; then tv="running"; else tv="FAILED (see /Volumes/ToshibaODEA/lanes/au-run2/RESULT.md or run.log)"; fi
  if [ -f $S/RESULT.md ]; then sb="DONE"; elif pgrep -f "au-toonz-server/PROMPT.md|feat-remote-opentoonz" >/dev/null || pgrep -f "claude -p --model sonnet" >/dev/null; then sb="running"; else sb="STOPPED (no RESULT.md)"; fi
  da="DONE"
  msg="Test video: $tv | Server build: $sb | Drive: $da"
  printf "%s  %s\n" "$(date '+%F %H:%M')" "$msg" >> /Volumes/ToshibaODEA/lanes/au-watch/STATUS.md
  if [[ $tv != running && $sb != running && $da != downloading* ]]; then
    osascript -e "display notification \"$msg\" with title \"AnimationUnlimited: all jobs finished\" sound name \"Hero\""
    afplay /System/Library/Sounds/Hero.aiff; exit 0
  fi
  osascript -e "display notification \"$msg\" with title \"AnimationUnlimited check\" sound name \"Glass\""
  afplay /System/Library/Sounds/Glass.aiff
  sleep 1800
done
