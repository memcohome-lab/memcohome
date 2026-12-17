package org.memorysymbiosis.app

import android.database.sqlite.SQLiteDatabase
import org.json.JSONObject
import java.io.OutputStream
import java.io.OutputStreamWriter
import java.nio.charset.StandardCharsets

/** 只读写出 TXT、MD 或 JSON 聊天记录。不改档案，也不上传。 */
object ChatExport {
    data class Result(val messages: Int, val bytes: Long, val skippedNoise: Int, val skippedDuplicate: Int)

    fun write(
        db: SQLiteDatabase,
        output: OutputStream,
        kind: String,
        appId: String,
        accountId: String,
        roleId: String,
        allLanes: Boolean,
        onProgress: ((Int) -> Unit)? = null,
        roleIds: Set<String>? = null,
        lanes: List<Triple<String, String, String>>? = null,
        already: Set<String>? = null,
        written: MutableSet<String>? = null,
    ): Result {
        val args = ArrayList<String>()
        val picked = if (allLanes) emptyList() else (roleIds?.toList() ?: listOf(roleId)).filter { it.isNotEmpty() }
        if (!allLanes && lanes != null && lanes.isEmpty()) throw IllegalStateException("EMPTY")
        if (!allLanes && lanes == null && picked.isEmpty()) throw IllegalStateException("EMPTY")
        val where = when {
            allLanes -> ""
            lanes != null -> {
                lanes.forEach {
                    args.add(it.first)
                    args.add(it.second)
                    args.add(it.third)
                }
                "WHERE " + lanes.joinToString(" OR ") { "(app_id=? AND account_id=? AND role_id=?)" }
            }
            else -> {
                args.add(appId)
                args.add(accountId)
                picked.forEach { args.add(it) }
                "WHERE app_id=? AND account_id=? AND role_id IN (${picked.joinToString(",") { "?" }})"
            }
        }
        val counter = CountingStream(output)
        val writer = OutputStreamWriter(counter, StandardCharsets.UTF_8)
        var messages = 0
        var skippedDuplicate = 0
        val seenIds = HashSet<String>()
        val reasons = ArrayList<String>()
        var laneKey: String? = null
        var firstLane = true
        var firstMessage = true
        val share = "你自主决定是否向可信 AI 分享，分享前了解隐私与留存规则。请不要公开分享。"
        if (kind == "json") {
            writer.write("""{"kind":"memory-symbiosis-chat","rewritten":false,"lanes":[""")
        } else if (kind == "txt") {
            writer.write("记忆共生聊天记录\n聊天原文没有改写。图片原件不在这个文件里。\n$share\n")
        } else {
            writer.write("# 记忆共生聊天记录\n\n聊天原文没有改写。图片原件不在这个文件里。\n\n$share\n")
        }
        db.rawQuery(
            """SELECT app_id, account_id, role_id, role_name, message_id, sender, sent_at, text, image_status
               FROM messages $where
               ORDER BY app_id, account_id, role_id, sent_at, message_id""",
            if (args.isEmpty()) null else args.toTypedArray(),
        ).use { cursor ->
            while (cursor.moveToNext()) {
                val app = cursor.getString(0) ?: ""
                val account = cursor.getString(1) ?: ""
                val role = cursor.getString(2) ?: ""
                val roleName = cursor.getString(3) ?: role
                val messageId = cursor.getString(4) ?: ""
                val sender = cursor.getString(5) ?: ""
                val sentAt = cursor.getString(6) ?: ""
                val text = cursor.getString(7) ?: ""
                val image = imageOf(cursor.getString(8))
                val stable = if (messageId.isEmpty()) "" else "$app\u0000$account\u0000$role\u0000$messageId"
                val mark = "$app\n$account\n$role\n$messageId"
                if (messageId.isNotEmpty() && already != null && mark in already) continue
                val reason = ChatKeep.skipReason(stable, seenIds)
                if (reason != null) {
                    skippedDuplicate += 1
                    if (reason !in reasons) reasons.add(reason)
                    continue
                }
                val current = "$app\u0000$account\u0000$role"
                if (current != laneKey) {
                    if (kind == "json" && laneKey != null) writer.write("]}")
                    laneKey = current
                    writeLane(writer, kind, app, account, role, roleName, firstLane)
                    firstLane = false
                    firstMessage = true
                }
                writeMessage(writer, kind, app, roleName, messageId, sender, sentAt, text, image, firstMessage)
                if (messageId.isNotEmpty()) written?.add(mark)
                firstMessage = false
                messages += 1
                if (messages % 200 == 0) onProgress?.invoke(messages)
            }
        }
        if (messages > 0) onProgress?.invoke(messages)
        if (kind == "json") {
            if (laneKey != null) writer.write("]}]") else writer.write("]")
            val reasonJson = reasons.joinToString(",") { json(it) }
            writer.write(""","message_count":$messages,"skipped_noise":0,"skipped_duplicate":$skippedDuplicate,"skipped_reasons":[$reasonJson]}""")
        }
        writer.flush()
        if (messages <= 0) throw IllegalStateException("EMPTY")
        return Result(messages, counter.total, 0, skippedDuplicate)
    }

    private class CountingStream(private val inner: OutputStream) : OutputStream() {
        var total: Long = 0
        override fun write(value: Int) {
            inner.write(value)
            total += 1
        }
        override fun write(buffer: ByteArray, offset: Int, length: Int) {
            inner.write(buffer, offset, length)
            total += length.toLong()
        }
    }

    fun friendlyTime(raw: String): String {
        if (raw.length in 10..13 && raw.all { it.isDigit() }) {
            val millis = if (raw.length <= 10) raw.toLong() * 1000 else raw.toLong()
            val whenAt = java.time.Instant.ofEpochMilli(millis).atZone(java.time.ZoneId.systemDefault())
            return java.time.format.DateTimeFormatter.ofPattern("yyyy年M月d日 HH:mm").format(whenAt)
        }
        if (raw.length < 16 || raw[4] != '-' || raw[7] != '-' || (raw[10] != 'T' && raw[10] != ' ') || raw[13] != ':') {
            return raw
        }
        val year = raw.substring(0, 4)
        val month = raw.substring(5, 7)
        val day = raw.substring(8, 10)
        val hour = raw.substring(11, 13)
        val minute = raw.substring(14, 16)
        if (!year.all { it.isDigit() } || !month.all { it.isDigit() } || !day.all { it.isDigit() }) return raw
        return year + "年" + month.trimStart('0').ifEmpty { "0" } + "月" + day.trimStart('0').ifEmpty { "0" } + "日 " + hour + ":" + minute
    }

    private fun writeLane(
        writer: OutputStreamWriter,
        kind: String,
        app: String,
        account: String,
        role: String,
        roleName: String,
        first: Boolean,
    ) {
        val label = LocalArchive.appLabel(app)
        if (kind == "txt") {
            writer.write("\n来源：$label\n账号：$account\n角色：$roleName\n")
            return
        }
        if (kind == "md") {
            writer.write("\n## $roleName\n\n- 来源：$label\n- 账号：$account\n- 角色编号：$role\n")
            return
        }
        if (!first) writer.write(",")
        writer.write(
            "{\"app_id\":${json(app)},\"app_name\":${json(label)},\"account_id\":${json(account)},\"role_id\":${json(role)},\"role_name\":${json(roleName)},\"messages\":["
        )
    }

    private fun writeMessage(
        writer: OutputStreamWriter,
        kind: String,
        app: String,
        roleName: String,
        messageId: String,
        sender: String,
        sentAt: String,
        text: String,
        image: String,
        first: Boolean,
    ) {
        val author = if (sender == "me") "我" else roleName
        val shown = friendlyTime(sentAt)
        val body = if (text.isEmpty()) "这条没有文字。" else text
        if (kind == "txt") {
            writer.write("\n$shown\n$author\n$body\n")
            if (image == "missing") writer.write("这张图片当时没有保存下来。\n")
            if (image == "present") writer.write("有一张图片。原件不在这个文本里，请到完整备份中查看。\n")
            return
        }
        if (kind == "md") {
            writer.write("\n### $shown · $author\n\n$body\n")
            if (image == "missing") writer.write("\n这张图片当时没有保存下来。\n")
            if (image == "present") writer.write("\n有一张图片。原件不在这个文本里，请到完整备份中查看。\n")
            return
        }
        if (!first) writer.write(",")
        val note = when (image) {
            "missing" -> "这张图片当时没有保存下来。"
            "present" -> "有一张图片。原件不在这个文本里，请到完整备份中查看。"
            else -> ""
        }
        writer.write(
            "{\"message_id\":${json(messageId)},\"sender\":${json(sender)},\"author\":${json(author)},\"sent_at\":${json(sentAt)},\"sent_at_text\":${json(shown)},\"text\":${json(text)},\"image\":${json(image)},\"image_note\":${json(note)},\"source\":${json(LocalArchive.appLabel(app))}}"
        )
    }

    private fun imageOf(status: String?): String = when (status) {
        "missing" -> "missing"
        "present" -> "present"
        else -> "none"
    }

    private fun json(value: String): String = JSONObject.quote(value)
}
