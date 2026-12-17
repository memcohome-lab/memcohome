package org.memorysymbiosis.app

import android.content.Context
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream

/**
 * 只编进测试安装包。读取已经放进应用私有目录的虚构库，不调用 su。
 * 这一步不能当成应用取得了 ROOT。
 */
object FixtureColdEntry {
    internal fun read(context: Context, target: File): ColdCapture {
        val incoming = File(context.filesDir, "fixture-chat.sqlite")
        if (!incoming.isFile || incoming.length() < 512) {
            return ColdCapture(null, "测试快照还没放进应用目录。")
        }
        listOf("", "-wal", "-shm", "-journal").forEach { File(target.path + it).delete() }
        FileInputStream(incoming).use { input ->
            FileOutputStream(target).use { output ->
                val buffer = ByteArray(8192)
                while (true) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    output.write(buffer, 0, count)
                }
                output.fd.sync()
            }
        }
        val header = ByteArray(16)
        FileInputStream(target).use { input ->
            if (input.read(header) < 16 || !String(header, Charsets.US_ASCII).startsWith("SQLite format 3")) {
                target.delete()
                return ColdCapture(null, "测试快照还没放进应用目录。")
            }
        }
        return ColdCapture("10001", null)
    }
}
