#!/system/bin/sh
# EVE 适配器专用的冷快照。通用同步流程不写死这个包名。
# 不结束来源进程，不写入 EVE 的目录。
set -eu
stop() { printf '%s\n' "$1" >&2; exit 2; }
[ "$#" -eq 0 ] || stop UNEXPECTED_ARGUMENTS
[ "$(id -u)" = 0 ] || stop ROOT_NOT_AUTHORIZED
pkg=com.tyrell.eve
dir=/data/user/0/com.tyrell.eve
dump=$(dumpsys package "$pkg") || stop PACKAGE_UNVERIFIED
code=$(printf '%s\n' "$dump" | sed -n 's/^[[:space:]]*versionCode=\([0-9][0-9]*\).*/\1/p')
name=$(printf '%s\n' "$dump" | sed -n 's/^[[:space:]]*versionName=\([^[:space:]]*\).*/\1/p')
case "$code:$name" in
  1655:1.6.2|1704:1.7.1|1737:1.7.2|1780:1.8.0) ;;
  *) stop SOURCE_APP_CHANGED ;;
esac
names=$(ps -A -o NAME) || stop PROCESS_STATE_UNKNOWN
if printf '%s\n' "$names" | grep -Eq '^com[.]tyrell[.]eve(:[^[:space:]]+)?[[:space:]]*$'; then
  stop SOURCE_STILL_OPEN
fi
set -- "$dir"/app_flutter/prod/OpenIM_v3_[0-9]*.db
[ -f "$1" ] || stop SOURCE_NOT_FOUND
[ ! -e "${2-}" ] || stop SOURCE_AMBIGUOUS
db=$1
file_set() {
  for suffix in '' -wal -shm -journal; do
    f="$db$suffix"
    [ ! -L "$f" ] || stop SOURCE_FILE_INVALID
    if [ -e "$f" ]; then
      [ -f "$f" ] || stop SOURCE_FILE_INVALID
      stat -c '%s' "$f" || stop SOURCE_STAT_FAILED
    else
      printf 'missing\n'
    fi
  done
}
before=$(file_set)
size() { if [ -e "$1" ]; then stat -c '%s' "$1"; else printf 0; fi; }
a=$(size "$db"); b=$(size "$db-wal"); c=$(size "$db-shm"); d=$(size "$db-journal")
[ "$a" -ge 512 ] && [ $((a + b + c + d)) -le 536870912 ] || stop SOURCE_SIZE_OUT_OF_RANGE
account=${db##*/OpenIM_v3_}
account=${account%.db}
printf 'OSS_COLD_V1 %s %s %s %s %s %s\n' "$a" "$b" "$c" "$d" "$code" "$account"
for suffix in '' -wal -shm -journal; do
  f="$db$suffix"
  if [ -f "$f" ]; then cat "$f" || stop SOURCE_STREAM_FAILED; fi
done
after=$(file_set)
[ "$before" = "$after" ] || stop SOURCE_CHANGED
printf '\nOSS_COLD_CONFIRMED\n'
