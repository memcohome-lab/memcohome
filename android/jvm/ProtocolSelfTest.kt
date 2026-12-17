package org.memorysymbiosis.app

import java.io.File

fun main(args: Array<String>) {
    val vectors = Json.parse(File(args[0]).readText()) as Map<*, *>
    val id = vectors["id"] as String
    check(Protocol.messageId("10001", "si_alpha", "c1", "s1") == id)
    val parsed = vectors["parsed"] as Map<*, *>
    val textImage = Protocol.parseContent(parsed["content"] as String)
    check(textImage.first == parsed["text"])
    check(textImage.second == parsed["image"])
    val plain = Protocol.parseContent("这句话里有 sourcePicture 这个词，但不是图片")
    check(plain.second == "none")
    val fp = vectors["fingerprint"] as String
    check(Protocol.fingerprint(id, "companion", "10", "虚构一句", "missing") == fp)
    val first = Protocol.changes(emptyMap(), listOf(
        mapOf("message_id" to "a", "fingerprint" to "1"),
        mapOf("message_id" to "b", "fingerprint" to "2"),
    ))
    check(first.size == 2)
    val second = Protocol.changes(mapOf("a" to "1", "b" to "2"), listOf(
        mapOf("message_id" to "a", "fingerprint" to "1"),
        mapOf("message_id" to "b", "fingerprint" to "9"),
        mapOf("message_id" to "c", "fingerprint" to "3"),
    ))
    check(second.map { it.getValue("message_id") } == listOf("b", "c"))
    val (kept, failed) = Protocol.commit(mapOf("a" to "1"), mapOf("b" to "2"), null)
    check(failed == "failed" && kept == mapOf("a" to "1"))
    val (partial, partialStatus) = Protocol.commit(
        mapOf("a" to "1"),
        mapOf("b" to "2", "c" to "3"),
        mapOf("ok" to true, "acked_ids" to listOf("b")),
    )
    check(partialStatus == "partial" && partial["b"] == "2" && "c" !in partial)
    val (done, ok) = Protocol.commit(
        partial,
        mapOf("c" to "3"),
        mapOf("ok" to true, "acked_ids" to listOf("c")),
    )
    check(ok == "ok" && done["c"] == "3")
    check(Protocol.transportAllowed("https://memories.example"))
    check(Protocol.transportAllowed("http://127.0.0.1:8765"))
    check(!Protocol.transportAllowed("http://192.168.1.8:8765"))
    check(!Protocol.transportAllowed("http://127.0.0.1.evil.test"))
    check(Protocol.enoughSpace(20_000_000, 1_000_000))
    check(!Protocol.enoughSpace(1_000, 1_000_000))
    val speech = Protocol.userResult("ok", 2, 0, true)
    check("今天新增 2 条" in speech && "有的图片当时没有保存下来" in speech)
    check("图片已经全部保存" !in speech)
    val paused = Protocol.userResult("paused_progress", 0, 0, false)
    check("同步进度损坏" in paused && "请不要卸载" in paused)
    val pages = Protocol.batches((0 until 100).map { mapOf("message_id" to it.toString(), "fingerprint" to "f") }, 80, 200 * 1024)
    check(pages.size == 2 && pages[0].size == 80 && pages[1].size == 20)
    val full = Protocol.nextPage(0, 80, 80)
    check(full.first == 80 && full.second)
    val tail = Protocol.nextPage(80, 49, 80)
    check(tail.first == 129 && !tail.second)
    check(Protocol.missingStableId(null, ""))
    check(!Protocol.missingStableId("c1", null))
    check("没有稳定编号" in Protocol.userResult("ok", 0, 0, false, 1))
    val origin = vectors["origin"] as String
    check(Protocol.serverOrigin(origin) == vectors["normalized"])
    check(Protocol.serverIdentity(origin) == vectors["identity"])
    check(Protocol.serverIdentity(vectors["alias"] as String) == vectors["identity"])
    check(Protocol.serverIdentity(vectors["other"] as String) != vectors["identity"])
    check(Protocol.serverOrigin(vectors["v6"] as String) == vectors["v6_normalized"])
    check(Protocol.serverIdentity(vectors["v6"] as String) == vectors["v6_identity"])
    val moved = Protocol.userResult("ok", 100, 0, false, 0, true)
    check("新的保存位置" in moved && "今天新增 100 条" in moved)
    check("新的保存位置" !in Protocol.userResult("ok", 100, 0, false))
    val lane = mapOf("role" to mapOf("a" to "1", "b" to "2"))
    val earlier = Protocol.BatchReceipt("a".repeat(64), "role", mapOf("a" to "1"))
    val later = Protocol.BatchReceipt("b".repeat(64), "role", mapOf("b" to "2"))
    val both = Protocol.reconcileReceipts(lane, listOf(earlier, later), setOf(earlier.id, later.id))
    check(both.third == 0 && both.first["role"]?.get("b") == "2" && both.second.size == 2)
    val lost = Protocol.reconcileReceipts(lane, listOf(earlier, later), setOf(earlier.id))
    check(lost.second.size == 1 && lost.first["role"] == mapOf("a" to "1") && lost.third == 1)
    val seen = HashSet<String>()
    check(ChatKeep.skipReason("m001", seen) == null)
    check(ChatKeep.skipReason("m002", seen) == null)
    check(ChatKeep.skipReason("m001", seen) == "同一稳定消息编号已经导出过，保留先出现的一条。")
    check(ChatKeep.skipReason("", seen) == null)
    check(ChatKeep.skipReason("", seen) == null)
    println("PROTOCOL_OK")
}
