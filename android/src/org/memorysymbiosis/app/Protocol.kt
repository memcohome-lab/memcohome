package org.memorysymbiosis.app

import java.security.MessageDigest

/** 与 Python phone_progress 使用同一套消息号、指纹、增量和回执规则。 */
object Protocol {
    const val MAX_SNAPSHOT_BYTES = 512L * 1024 * 1024
    private val imageKeys = setOf("sourcePicture", "bigPicture", "snapshotPicture")

    fun messageId(account: String, conversation: String, client: String?, server: String?): String {
        val raw = "[" + json(account) + "," + json(conversation) + "," + json(client ?: "") + "," + json(server ?: "") + "]"
        return sha(raw)
    }

    fun parseContent(content: String?): Pair<String, String> {
        if (content.isNullOrEmpty()) return "" to "none"
        val tree = try {
            Json.parse(content)
        } catch (_: Exception) {
            return content to "none"
        }
        if (tree !is Map<*, *>) return content to "none"
        val text = findText(tree, 0)
        val image = if (hasImage(tree)) "missing" else "none"
        return text to image
    }

    private fun findText(tree: Map<*, *>, depth: Int): String {
        val direct = textAt(tree, listOf("textElem", "content"))
            ?: textAt(tree, listOf("data", "content"))
            ?: textAt(tree, listOf("data", "data", "content"))
            ?: textAt(tree, listOf("content"))
        if (!direct.isNullOrEmpty()) return direct
        if (depth >= 3) return direct ?: ""
        val nested = tree["data"]
        if (nested is String && nested.startsWith("{")) {
            val inner = try {
                Json.parse(nested)
            } catch (_: Exception) {
                null
            }
            if (inner is Map<*, *>) {
                val again = findText(inner, depth + 1)
                if (again.isNotEmpty()) return again
            }
        }
        return direct ?: ""
    }

    const val PRODUCT_VERSION = "0.2.1"

    fun fingerprint(id: String, sender: String, sentAt: String, text: String, imageStatus: String, imageSha: String = ""): String {
        val raw = listOf(
            "\"deleted\":false",
            "\"id\":${json(id)}",
            "\"image_sha\":${json(imageSha)}",
            "\"image_status\":${json(imageStatus)}",
            "\"sender\":${json(sender)}",
            "\"sent_at\":${json(sentAt)}",
            "\"text\":${json(text)}",
        ).joinToString(",", "{", "}")
        return sha(raw)
    }

    fun changes(saved: Map<String, String>, messages: List<Map<String, String>>): List<Map<String, String>> {
        return messages.filter { saved[it.getValue("message_id")] != it.getValue("fingerprint") }
    }

    fun batches(messages: List<Map<String, String>>, maxCount: Int = 80, maxBytes: Int = 200 * 1024): List<List<Map<String, String>>> {
        val groups = mutableListOf<List<Map<String, String>>>()
        var current = mutableListOf<Map<String, String>>()
        var size = 2
        for (message in messages) {
            val encoded = canonical(message).toByteArray(Charsets.UTF_8).size
            var extra = if (current.isEmpty()) encoded else encoded + 1
            if (current.isNotEmpty() && (current.size >= maxCount || size + extra > maxBytes)) {
                groups.add(current)
                current = mutableListOf()
                size = 2
                extra = encoded
            }
            current.add(message)
            size += extra
        }
        if (current.isNotEmpty()) groups.add(current)
        return groups
    }

    fun canonical(message: Map<String, String>): String {
        return message.keys.sorted().joinToString(",", "{", "}") { key ->
            json(key) + ":" + json(message.getValue(key))
        }
    }

    fun commit(saved: Map<String, String>, pending: Map<String, String>, receipt: Map<String, Any?>?): Pair<Map<String, String>, String> {
        if (receipt?.get("ok") != true) return saved.toMap() to "failed"
        val acked = receipt["acked_ids"] as? List<*> ?: return saved.toMap() to "failed"
        if (acked.any { it !is String }) return saved.toMap() to "failed"
        val ids = acked.filterIsInstance<String>()
        if (ids.size != ids.toSet().size || !pending.keys.containsAll(ids)) return saved.toMap() to "failed"
        val updated = saved.toMutableMap()
        ids.forEach { updated[it] = pending.getValue(it) }
        return updated.toMap() to if (ids.toSet() == pending.keys) "ok" else "partial"
    }

    fun transportAllowed(url: String): Boolean {
        val trimmed = url.trim()
        val scheme = trimmed.substringBefore("://").lowercase()
        val rest = trimmed.substringAfter("://", "")
        if (rest.isEmpty() || "@" in rest.substringBefore("/")) return false
        val hostPort = rest.substringBefore("/").substringBefore("?")
        val host = if (hostPort.startsWith("[")) hostPort.substringBefore("]") else hostPort.substringBefore(":")
        val normalized = host.lowercase()
        if (scheme == "https") return normalized.isNotEmpty()
        return scheme == "http" && normalized in setOf("127.0.0.1", "localhost", "::1")
    }

    fun enoughSpace(available: Long, needed: Long): Boolean = available >= needed + 8L * 1024 * 1024

    fun nextPage(offset: Int, rawCount: Int, pageSize: Int): Pair<Int, Boolean> {
        if (rawCount <= 0) return offset to false
        return offset + rawCount to (rawCount >= pageSize)
    }

    fun missingStableId(client: String?, server: String?): Boolean {
        return client.isNullOrEmpty() && server.isNullOrEmpty()
    }

    data class BatchReceipt(val id: String, val lane: String, val items: Map<String, String>)

    fun reconcileReceipts(
        lanes: Map<String, Map<String, String>>,
        receipts: List<BatchReceipt>,
        present: Set<String>,
    ): Triple<Map<String, Map<String, String>>, List<BatchReceipt>, Int> {
        if (receipts.isEmpty()) return Triple(lanes, receipts, 0)
        val kept = mutableListOf<BatchReceipt>()
        val dropped = mutableListOf<BatchReceipt>()
        var gap = false
        for (receipt in receipts) {
            if (!gap && receipt.id in present) {
                kept.add(receipt)
            } else {
                gap = true
                dropped.add(receipt)
            }
        }
        if (dropped.isEmpty()) return Triple(lanes, receipts, 0)
        val updated = lanes.mapValues { it.value.toMutableMap() }.toMutableMap()
        val removed = mutableSetOf<Pair<String, String>>()
        for (receipt in dropped.asReversed()) {
            val lane = updated[receipt.lane] ?: continue
            for ((messageId, fingerprint) in receipt.items) {
                if (lane[messageId] == fingerprint) {
                    lane.remove(messageId)
                    removed.add(receipt.lane to messageId)
                }
            }
        }
        for (receipt in kept) {
            val lane = updated.getOrPut(receipt.lane) { mutableMapOf() }
            for ((messageId, fingerprint) in receipt.items) {
                if ((receipt.lane to messageId) in removed) lane[messageId] = fingerprint
            }
        }
        return Triple(updated.mapValues { it.value.toMap() }, kept.toList(), dropped.sumOf { it.items.size })
    }

    fun serverOrigin(url: String): String {
        val trimmed = url.trim()
        val scheme = trimmed.substringBefore("://").lowercase()
        val rest = trimmed.substringAfter("://", "")
        if (scheme !in setOf("http", "https") || rest.isEmpty()) error("SERVER")
        val authorityAndPath = rest
        if ("@" in authorityAndPath.substringBefore("/").substringBefore("?").substringBefore("#")) error("SERVER")
        val authority = authorityAndPath.substringBefore("/").substringBefore("?").substringBefore("#")
        val pathOnly = authorityAndPath.removePrefix(authority).substringBefore("?").substringBefore("#")
        val host: String
        val port: Int
        if (authority.startsWith("[")) {
            val end = authority.indexOf(']')
            if (end < 1) error("SERVER")
            host = authority.substring(1, end).lowercase()
            val portPart = authority.substring(end + 1)
            port = when {
                portPart.isEmpty() -> if (scheme == "https") 443 else 80
                portPart.startsWith(":") && portPart.removePrefix(":").all { it.isDigit() } -> portPart.removePrefix(":").toInt()
                else -> error("SERVER")
            }
        } else {
            val colon = authority.lastIndexOf(':')
            if (colon >= 0 && authority.indexOf(':') == colon) {
                host = authority.substring(0, colon).lowercase()
                val portText = authority.substring(colon + 1)
                if (portText.isEmpty() || !portText.all { it.isDigit() }) error("SERVER")
                port = portText.toInt()
            } else if (colon >= 0) {
                error("SERVER")
            } else {
                host = authority.lowercase()
                port = if (scheme == "https") 443 else 80
            }
        }
        if (host.isEmpty() || port !in 1..65535) error("SERVER")
        val path = when {
            pathOnly == "/" -> ""
            pathOnly.endsWith("/") -> pathOnly.trimEnd('/')
            else -> pathOnly
        }
        val hostPart = if (':' in host) "[$host]" else host
        return "$scheme://$hostPart:$port$path"
    }

    fun serverIdentity(url: String): String = sha(serverOrigin(url))

    fun userResult(status: String, newCount: Int, updatedCount: Int, missingImages: Boolean, anomalyCount: Int = 0,
                   freshPlace: Boolean = false): String {
        var text = when (status) {
            "failed" -> "这次没有保存成功。已经保存的回忆还在，可以再点一次同步。"
            "partial" -> "这次只保存了一部分。请再点一次同步。"
            "paused_progress" -> "同步进度损坏，已暂停。已经保存的回忆还在。请不要卸载，也不要清除数据。"
            "network" -> "网络没有连上。已经保存的回忆还在，可以再点一次同步。"
            "server" -> "服务器没有接受这次保存。已经保存的回忆还在，可以再点一次同步。"
            "parse" -> "服务器返回的内容无法识别。已经保存的回忆还在，可以再点一次同步。"
            "space" -> "手机空间不够，这次先暂停。已经保存的回忆还在。"
            "timeout" -> "读取超时，已暂停。已经保存的回忆还在。"
            else -> when {
                newCount > 0 -> "今天新增 $newCount 条，已成功保存。"
                updatedCount > 0 -> "有 $updatedCount 条聊天后来改过，已经更新。"
                else -> "没有新的聊天。已经保存过的不会重复。"
            }
        }
        if (freshPlace && (status == "ok" || status == "partial")) {
            text = "这是一个新的保存位置。旧的进度还在，这次会把已经读到的聊天重新完整保存。" + text
        }
        val spoken = if (missingImages && status == "ok") text + "有的图片当时没有保存下来。" else text
        return if (anomalyCount > 0) spoken + "有 $anomalyCount 条聊天没有稳定编号，没有保存。" else spoken
    }

    private fun textAt(node: Map<*, *>, path: List<String>): String? {
        var current: Any? = node
        for (part in path) {
            if (current !is Map<*, *> || part !in current) return null
            current = current[part]
        }
        return current as? String
    }

    private fun hasImage(node: Any?): Boolean {
        return when (node) {
            is Map<*, *> -> node.any { (key, value) ->
                (key in imageKeys && (value is Map<*, *> || value is List<*>)) || hasImage(value)
            }
            is List<*> -> node.any { hasImage(it) }
            else -> false
        }
    }

    fun json(value: String): String = buildString {
        append('"')
        value.forEach { ch ->
            when (ch) {
                '\\' -> append("\\\\")
                '"' -> append("\\\"")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                else -> append(ch)
            }
        }
        append('"')
    }

    fun sha(text: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(text.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }
    }
}

/** 只解析本协议会遇到的 JSON。 */
object Json {
    fun parse(raw: String): Any? = Parser(raw).parseValue()

    private class Parser(val raw: String) {
        var index = 0
        fun parseValue(): Any? {
            skip()
            if (index >= raw.length) error("JSON")
            return when (raw[index]) {
                '{' -> parseObject()
                '[' -> parseArray()
                '"' -> parseString()
                't' -> literal("true", true)
                'f' -> literal("false", false)
                'n' -> literal("null", null)
                else -> parseNumber()
            }
        }
        private fun parseObject(): Map<String, Any?> {
            expect('{')
            val values = linkedMapOf<String, Any?>()
            skip()
            if (peek('}')) return values
            while (true) {
                skip()
                val key = parseString()
                skip(); expect(':')
                values[key] = parseValue()
                skip()
                if (peek('}')) return values
                expect(',')
            }
        }
        private fun parseArray(): List<Any?> {
            expect('[')
            val values = mutableListOf<Any?>()
            skip()
            if (peek(']')) return values
            while (true) {
                values.add(parseValue())
                skip()
                if (peek(']')) return values
                expect(',')
            }
        }
        private fun parseString(): String {
            expect('"')
            val text = StringBuilder()
            while (index < raw.length) {
                val ch = raw[index++]
                when (ch) {
                    '"' -> return text.toString()
                    '\\' -> {
                        val escaped = raw[index++]
                        text.append(when (escaped) {
                            '"', '\\', '/' -> escaped
                            'b' -> '\b'
                            'f' -> '\u000c'
                            'n' -> '\n'
                            'r' -> '\r'
                            't' -> '\t'
                            'u' -> raw.substring(index, index + 4).toInt(16).toChar().also { index += 4 }
                            else -> error("JSON")
                        })
                    }
                    else -> text.append(ch)
                }
            }
            error("JSON")
        }
        private fun parseNumber(): Double {
            val start = index
            if (raw[index] == '-') index++
            while (index < raw.length && raw[index].isDigit()) index++
            return raw.substring(start, index).toDouble()
        }
        private fun literal(word: String, value: Any?): Any? {
            if (!raw.startsWith(word, index)) error("JSON")
            index += word.length
            return value
        }
        private fun skip() { while (index < raw.length && raw[index].isWhitespace()) index++ }
        private fun expect(ch: Char) { skip(); if (index >= raw.length || raw[index] != ch) error("JSON"); index++ }
        private fun peek(ch: Char): Boolean { skip(); if (index < raw.length && raw[index] == ch) { index++; return true }; return false }
    }
}
