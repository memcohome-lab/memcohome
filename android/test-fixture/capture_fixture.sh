#!/system/bin/sh
# 只在测试安装包里使用的虚构来源。不是已发布的聊天软件。
# 不结束进程，不写入来源文件。
set -eu
stop() { printf '%s\n' "$1" >&2; exit 2; }
[ "$#" -eq 0 ] || stop UNEXPECTED_ARGUMENTS
[ "$(id -u)" = 0 ] || stop ROOT_NOT_AUTHORIZED
db=/data/local/tmp/ms-fixture/chat.db
[ -f "$db" ] || stop SOURCE_NOT_FOUND
[ ! -L "$db" ] || stop SOURCE_FILE_INVALID
if [ -e /data/local/tmp/ms-fixture/OPEN ]; then
  stop SOURCE_STILL_OPEN
fi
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
account=10001
printf 'OSS_COLD_V1 %s %s %s %s %s %s\n' "$a" "$b" "$c" "$d" 1 "$account"
for suffix in '' -wal -shm -journal; do
  f="$db$suffix"
  if [ -f "$f" ]; then cat "$f" || stop SOURCE_STREAM_FAILED; fi
done
after=$(file_set)
[ "$before" = "$after" ] || stop SOURCE_CHANGED
printf '\nOSS_COLD_CONFIRMED\n'
