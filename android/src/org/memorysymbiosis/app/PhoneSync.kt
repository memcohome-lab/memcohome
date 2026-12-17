package org.memorysymbiosis.app

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.os.StatFs
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import java.nio.file.AtomicMoveNotSupportedException
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/** 退出聊天软件后的只读冷快照。进度按档案身份、来源、账号、角色分开。 */
class PhoneSync(private val context: Context) {
    fun inspect(source: ChatSource): String {
        val report = try {
            inspectBody(source)
        } catch (_: Exception) {
            "检查没有完成。没有上传，也没有改聊天软件的数据库。"
        }
        Log.i("MsOssInspect", report)
        return report
    }

    fun sync(
        server: String,
        token: String,
        source: ChatSource,
        only: Set<String>? = null,
        onProgress: ((Int) -> Unit)? = null,
    ): String {
        return try {
            syncBody(server, token, source, only, onProgress)
        } catch (error: SyncProblem) {
            Protocol.userResult(error.status, 0, 0, false)
        } catch (error: java.io.IOException) {
            val detail = error.message ?: ""
            if ("ENOSPC" in detail || "No space" in detail) Protocol.userResult("space", 0, 0, false)
            else Protocol.userResult("failed", 0, 0, false)
        } catch (_: Exception) {
            Protocol.userResult("failed", 0, 0, false)
        }
    }

    /** 上传已经写好的本地库。不调用 su，也不读取其他聊天软件。 */
    fun syncPrepared(
        server: String,
        token: String,
        source: ChatSource,
        snapshot: File,
        account: String,
        only: Set<String>? = null,
        onProgress: ((Int) -> Unit)? = null,
    ): String {
        return try {
            if (server.isBlank() || token.isBlank()) return "请先填写并记住你的服务器。"
            if (!Protocol.transportAllowed(server)) {
                return "远程保存必须使用加密的 https 地址。只有本机测试才可以使用 http://127.0.0.1。"
            }
            var last = -1
            fun report(percent: Int) {
                val next = percent.coerceIn(0, 99)
                if (next == last) return
                last = next
                try {
                    onProgress?.invoke(next)
                } catch (_: Exception) {
                }
            }
            uploadParsed(ServerDestination(server.trim(), token.trim()), account, snapshot, source, only) { scanned, planned ->
                val tail = if (planned <= 0L) 0 else (scanned.coerceAtMost(planned) * 99 / planned).toInt()
                report(tail)
            }
        } catch (error: SyncProblem) {
            Protocol.userResult(error.status, 0, 0, false)
        } catch (error: java.io.IOException) {
            val detail = error.message ?: ""
            if ("ENOSPC" in detail || "No space" in detail) Protocol.userResult("space", 0, 0, false)
            else Protocol.userResult("failed", 0, 0, false)
        } catch (_: Exception) {
            Protocol.userResult("failed", 0, 0, false)
        }
    }

    private fun inspectBody(source: ChatSource): String {
        val identity = suText("id")
        if (identity == null || !uidZero(identity)) {
            return "ROOT 没有通过。记忆共生自己的进程执行 su -c id 后没有得到 uid=0。请允许这个开源版使用 ROOT，再试一次。没有上传。"
        }
        if (source !is EveSource) {
            return "ROOT 已通过，应用进程是 uid=0。这个来源还不能检查。没有上传。"
        }
        val dump = suText("dumpsys package ${EveSource.packageName}")
        if (dump == null || "Unable to find package" in dump) {
            return "ROOT 已通过，应用进程是 uid=0。没有安装 EVE。没有上传。"
        }
        val code = dumpField(dump, "versionCode")?.toIntOrNull()
        val name = dumpField(dump, "versionName")
        val supported = code != null && EveSource.supportedVersions[code] == name
        if (!supported) {
            val shown = if (name.isNullOrBlank()) "未知版本" else name
            return "ROOT 已通过，应用进程是 uid=0。EVE 版本 $shown 不在当前适配器支持范围内。没有读取数据库，没有上传。"
        }
        val snapshot = File(context.cacheDir, source.appId + "-inspect.sqlite")
        cleanup(snapshot)
        try {
            val captured = streamSnapshot(snapshot, source)
            if (captured.error != null) {
                val waiting = captured.error.contains("退出聊天软件")
                val detail = if (waiting) "来源软件还开着。请手动退出 EVE 后再检查。没有强制结束它。" else captured.error
                val code = captured.code?.let { "检查码 $it。" } ?: ""
                val sight = if (captured.code == "SOURCE_NOT_FOUND") {
                    val again = suText("id").orEmpty()
                    val domain = when {
                        "u:r:ksu" in again -> "ksu"
                        "u:r:su" in again -> "su"
                        else -> "limited"
                    }
                    val seen = suText(
                        "if [ -f /data/user/0/${EveSource.packageName}/app_flutter/prod/OpenIM_v3_[0-9]*.db ]; then echo YES; else echo NO; fi",
                        mountMaster = true,
                    )?.lineSequence()?.map { it.trim() }?.lastOrNull { it == "YES" || it == "NO" } ?: "未知"
                    "应用根域 $domain。聊天库可见 $seen。"
                } else {
                    ""
                }
                return "ROOT 已通过，应用进程是 uid=0。EVE 版本 $name 受支持。$detail $code $sight 没有上传。"
            }
            val database = try {
                SQLiteDatabase.openDatabase(snapshot.path, null, SQLiteDatabase.OPEN_READONLY)
            } catch (_: Exception) {
                return "ROOT 已通过，应用进程是 uid=0。EVE 版本 $name 受支持。冷快照已取得，但 SQLite 无法只读打开。临时文件已删除。没有上传。"
            }
            try {
                val heads = try {
                    source.readConversations(database)
                } catch (_: Exception) {
                    return "ROOT 已通过，应用进程是 uid=0。EVE 版本 $name 受支持。冷快照已只读打开，会话列表无法识别。临时文件已删除。没有上传。"
                }
                var rawRows = 0
                var messages = 0
                var missing = 0
                var unread = 0
                for (head in heads) {
                    var offset = 0
                    try {
                        while (true) {
                            val page = source.readPage(database, captured.account ?: "", head.id, head.name, offset, PAGE)
                            rawRows += page.rawCount
                            messages += page.messages.size
                            missing += page.anomalies.size
                            val step = Protocol.nextPage(offset, page.rawCount, PAGE)
                            offset = step.first
                            if (!step.second) break
                        }
                    } catch (_: Exception) {
                        unread += 1
                    }
                }
                return "ROOT 已通过。应用进程 su -c id 得到 uid=0。EVE 版本 $name 受支持。来源软件已退出。冷快照完整，SQLite 已只读打开。会话 ${heads.size} 个，消息 $messages 条，原始行 $rawRows 条。缺稳定编号 $missing 条。无法识别的会话 $unread 个。临时快照已删除。没有上传。"
            } finally {
                database.close()
            }
        } finally {
            cleanup(snapshot)
        }
    }

    private fun suText(command: String, mountMaster: Boolean = false): String? {
        val process = try {
            val builder = if (mountMaster) ProcessBuilder("su", "-M", "-c", command) else ProcessBuilder("su", "-c", command)
            builder.start()
        } catch (_: Exception) {
            return null
        }
        val errors = Thread {
            try {
                process.errorStream.use { input ->
                    val buffer = ByteArray(1024)
                    while (input.read(buffer) >= 0) Unit
                }
            } catch (_: Exception) {
            }
        }
        errors.isDaemon = true
        errors.start()
        val output = StringBuilder()
        try {
            process.inputStream.use { input ->
                val buffer = ByteArray(4096)
                while (output.length < 2_000_000) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    output.append(String(buffer, 0, count, Charsets.UTF_8))
                }
            }
        } catch (_: Exception) {
            process.destroyForcibly()
            return null
        }
        val finished = try {
            process.waitFor(60, TimeUnit.SECONDS)
        } catch (_: InterruptedException) {
            false
        }
        errors.join(1000)
        if (!finished || process.exitValue() != 0) {
            process.destroyForcibly()
            return null
        }
        return output.toString()
    }

    private fun uidZero(text: String): Boolean {
        val mark = "uid=0"
        return text.lineSequence().any { line ->
            val at = line.indexOf(mark)
            at >= 0 && (at + mark.length == line.length || !line[at + mark.length].isDigit())
        }
    }

    private fun dumpField(dump: String, key: String): String? {
        val prefix = "$key="
        for (line in dump.lineSequence()) {
            val trimmed = line.trim()
            if (!trimmed.startsWith(prefix)) continue
            return trimmed.removePrefix(prefix).substringBefore(" ").substringBefore("\t")
        }
        return null
    }

    private fun syncBody(
        server: String,
        token: String,
        source: ChatSource,
        only: Set<String>? = null,
        onProgress: ((Int) -> Unit)? = null,
    ): String {
        if (server.isBlank() || token.isBlank()) return "请先填写并记住你的服务器。"
        if (!Protocol.transportAllowed(server)) {
            return "远程保存必须使用加密的 https 地址。只有本机测试才可以使用 http://127.0.0.1。"
        }
        var last = -1
        fun report(percent: Int) {
            val next = percent.coerceIn(0, 99)
            if (next == last) return
            last = next
            try {
                onProgress?.invoke(next)
            } catch (_: Exception) {
            }
        }
        val snapshot = File(context.cacheDir, source.appId + "-cold.sqlite")
        val captured = streamSnapshot(snapshot, source) { copied, total ->
            if (total > 0) report((copied * 30 / total).toInt())
        }
        if (captured.error != null) {
            cleanup(snapshot)
            return captured.error
        }
        val account = captured.account ?: run {
            cleanup(snapshot)
            return "这次没有取得完整记录，已暂停。已经保存的回忆还在。"
        }
        return try {
            uploadParsed(ServerDestination(server.trim(), token.trim()), account, snapshot, source, only) { scanned, planned ->
                val tail = if (planned <= 0L) 30 else (30 + scanned.coerceAtMost(planned) * 69 / planned).toInt()
                report(tail)
            }
        } finally {
            cleanup(snapshot)
        }
    }

    /** 只写入这台手机。不连接服务器，也不上传。进度是已处理的比例，完成前最高 99。 */
    fun saveOnPhone(source: ChatSource, only: Set<String>? = null, onProgress: ((Int) -> Unit)? = null): String {
        var last = -1
        fun report(percent: Int) {
            val next = percent.coerceIn(0, 99)
            if (next == last) return
            last = next
            try {
                onProgress?.invoke(next)
            } catch (_: Exception) {
            }
        }
        val snapshot = File(context.cacheDir, source.appId + "-cold.sqlite")
        return try {
            val captured = streamSnapshot(snapshot, source) { copied, total ->
                if (total > 0) report((copied * 30 / total).toInt())
            }
            if (captured.error != null) return captured.error
            val account = captured.account ?: return "这次没有取得完整记录，已暂停。已经保存的回忆还在。"
            uploadParsed(LocalDestination(), account, snapshot, source, only) { scanned, planned ->
                val tail = if (planned <= 0L) 30 else (30 + scanned.coerceAtMost(planned) * 69 / planned).toInt()
                report(tail)
            }
        } catch (error: SyncProblem) {
            Protocol.userResult(error.status, 0, 0, false)
        } catch (error: java.io.IOException) {
            val detail = error.message ?: ""
            if ("ENOSPC" in detail || "No space" in detail) Protocol.userResult("space", 0, 0, false)
            else Protocol.userResult("failed", 0, 0, false)
        } catch (_: Exception) {
            Protocol.userResult("failed", 0, 0, false)
        } finally {
            cleanup(snapshot)
        }
    }

    /** 把调用方已经准备好的快照写入本机档案。不调用 su。 */
    fun savePreparedOnPhone(source: ChatSource, snapshot: File, account: String, only: Set<String>? = null): String {
        return try {
            uploadParsed(LocalDestination(), account, snapshot, source, only)
        } catch (error: SyncProblem) {
            Protocol.userResult(error.status, 0, 0, false)
        } catch (error: java.io.IOException) {
            val detail = error.message ?: ""
            if ("ENOSPC" in detail || "No space" in detail) Protocol.userResult("space", 0, 0, false)
            else Protocol.userResult("failed", 0, 0, false)
        } catch (error: Exception) {
            android.util.Log.i("MsOssLocal", error.javaClass.simpleName + " " + (error.message ?: "").take(240))
            Protocol.userResult("failed", 0, 0, false)
        }
    }

    private fun streamSnapshot(
        target: File,
        source: ChatSource,
        onBytes: ((Long, Long) -> Unit)? = null,
    ): ColdCapture {
        val script = context.assets.open(source.scriptAsset).bufferedReader().readText()
        val process = try {
            ProcessBuilder("su", "-M", "-c", script).start()
        } catch (_: Exception) {
            return ColdCapture(null, "还没有获得 ROOT 权限。请先允许记忆共生使用 ROOT，再试一次。")
        }
        val errors = StringBuilder()
        val errThread = Thread {
            try {
                // 进程结束时错误流可能被关掉。这个异常不能再把整个应用带走。
                process.errorStream.use { input ->
                    val buffer = ByteArray(4096)
                    while (true) {
                        val count = input.read(buffer)
                        if (count < 0) break
                        if (errors.length < 4000) errors.append(String(buffer, 0, count, Charsets.UTF_8))
                    }
                }
            } catch (_: Exception) {
            }
        }
        errThread.isDaemon = true
        errThread.start()
        val started = System.nanoTime()
        val budgetNanos = 120L * 1_000_000_000L
        val stop = AtomicBoolean(false)
        val killed = AtomicBoolean(false)
        val watch = Thread {
            while (!stop.get()) {
                if (System.nanoTime() - started >= budgetNanos) {
                    killed.set(true)
                    process.destroyForcibly()
                    return@Thread
                }
                try {
                    Thread.sleep(200)
                } catch (_: InterruptedException) {
                    return@Thread
                }
            }
        }
        watch.isDaemon = true
        watch.start()
        try {
            val header = readLine(process.inputStream, 240)
            if (killed.get()) return timeout(process, target)
            if (header == null || !header.startsWith("OSS_COLD_V1 ")) {
                if (!process.waitFor(5, TimeUnit.SECONDS)) process.destroyForcibly()
                errThread.join(2000)
                val why = marker(errors) ?: if (header == null) "NO_HEADER" else "BAD_HEADER"
                return fail(process, target, errors, paused(errors), why)
            }
            val parts = header.removePrefix("OSS_COLD_V1 ").split(" ")
            if (parts.size < 6 || !parts[5].all { it.isDigit() }) return fail(process, target, errors, paused(errors), "ACCOUNT_SHAPE")
            val lengths = parts.take(4).map { it.toLongOrNull() ?: return fail(process, target, errors, paused(errors)) }
            val total = lengths.sum()
            if (lengths[0] < 512 || total > Protocol.MAX_SNAPSHOT_BYTES) {
                return fail(process, target, errors, "这次的聊天记录太大，已暂停。已经保存的回忆还在。")
            }
            val free = StatFs(context.cacheDir.absolutePath).availableBytes
            if (!Protocol.enoughSpace(free, total)) {
                return fail(process, target, errors, Protocol.userResult("space", 0, 0, false))
            }
            var copied = 0L
            listOf("", "-wal", "-shm", "-journal").zip(lengths).forEach { (suffix, length) ->
                if (length > 0) {
                    copyExact(process.inputStream, File(target.path + suffix), length) { delta ->
                        copied += delta
                        onBytes?.invoke(copied, total)
                    }
                }
            }
            val trailer = readTrailer(process.inputStream)
            if (killed.get()) return timeout(process, target)
            if ("OSS_COLD_CONFIRMED" !in trailer) return fail(process, target, errors, paused(errors), marker(errors) ?: "NO_TRAILER")
            if (killed.get()) return timeout(process, target)
            val remaining = budgetNanos - (System.nanoTime() - started)
            if (remaining <= 0 || !process.waitFor(remaining, TimeUnit.NANOSECONDS)) {
                return timeout(process, target)
            }
            errThread.join(2000)
            if ("SOURCE_STILL_OPEN" in errors) return ColdCapture(null, "请先退出聊天软件，再点击继续。").also { cleanup(target) }
            if ("SOURCE_APP_CHANGED" in errors) return ColdCapture(null, "这个聊天软件更新后暂时无法读取，之前保存的回忆还在。").also { cleanup(target) }
            if (process.exitValue() != 0) return ColdCapture(null, paused(errors), marker(errors) ?: "EXIT_${process.exitValue()}").also { cleanup(target) }
            return ColdCapture(parts[5], null)
        } catch (_: Exception) {
            process.destroyForcibly()
            cleanup(target)
            if (killed.get()) return ColdCapture(null, Protocol.userResult("timeout", 0, 0, false))
            return ColdCapture(null, paused(errors), "READ_FAIL")
        } finally {
            stop.set(true)
        }
    }

    private interface SaveDestination {
        val origin: String
        fun identity(): String
        fun present(ids: List<String>): Set<String>
        fun apply(appId: String, account: String, role: String, roleName: String, mode: String,
                  batch: List<Map<String, String>>): Map<String, Any?>?
    }

    private inner class ServerDestination(val server: String, val token: String) : SaveDestination {
        override val origin = Protocol.serverOrigin(server)
        override fun identity() = archiveIdentity(server, token)
        override fun present(ids: List<String>) = confirmedReceipts(server, token, ids)
        override fun apply(appId: String, account: String, role: String, roleName: String, mode: String,
                           batch: List<Map<String, String>>) = post(server, token, appId, account, role, roleName, mode, batch)
    }

    private inner class LocalDestination : SaveDestination {
        override val origin = "phone-local"
        override fun identity() = LocalArchive.open(context).use { it.archiveId() }
        override fun present(ids: List<String>) = LocalArchive.open(context).use { it.presentReceipts(ids) }
        override fun apply(appId: String, account: String, role: String, roleName: String, mode: String,
                           batch: List<Map<String, String>>): Map<String, Any?> {
            return try {
                LocalArchive.open(context).use { it.applyBatch(appId, account, role, roleName, mode, batch) }
            } catch (_: android.database.sqlite.SQLiteFullException) {
                throw SyncProblem("space")
            }
        }
    }

    /** 只清掉服务器上这些角色。不改手机上已经保存的聊天，也不读取正文。 */
    fun forgetOnServer(server: String, token: String, lanes: List<Triple<String, String, String>>): String {
        if (server.isBlank() || token.isBlank()) return "请先填写并记住你的服务器。"
        if (!Protocol.transportAllowed(server)) {
            return "远程保存必须使用加密的 https 地址。只有本机测试才可以使用 http://127.0.0.1。"
        }
        if (lanes.isEmpty()) return "没有可重置的角色。"
        val identity = try {
            archiveIdentity(server, token)
        } catch (error: SyncProblem) {
            return if (error.status == "network") "连不上服务器。手机上的回忆还在。" else "服务器没有接受这次重置。手机上的回忆还在。"
        }
        val grouped = linkedMapOf<Pair<String, String>, MutableList<String>>()
        lanes.forEach { grouped.getOrPut(it.first to it.second) { mutableListOf() }.add(it.third) }
        var removed = 0
        try {
            for ((lane, ids) in grouped) {
                val body = JSONObject()
                    .put("app_id", lane.first)
                    .put("account_id", lane.second)
                    .put("role_ids", org.json.JSONArray(ids))
                val connection = URL(server.trimEnd('/') + "/api/forget").openConnection() as HttpURLConnection
                connection.connectTimeout = 20000
                connection.readTimeout = 20000
                connection.requestMethod = "POST"
                connection.setRequestProperty("Authorization", "Bearer $token")
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                connection.doOutput = true
                connection.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
                val code = connection.responseCode
                if (code == 404) return "这台服务器还不能重置。请先更新服务器程序。手机上的回忆还在。"
                if (code != 200) return "服务器没有接受这次重置。手机上的回忆还在。"
                val receipt = JSONObject(connection.inputStream.bufferedReader().readText())
                if (!receipt.optBoolean("ok")) return "服务器没有接受这次重置。手机上的回忆还在。"
                removed += receipt.optInt("removed")
            }
        } catch (_: Exception) {
            return "连不上服务器。手机上的回忆还在。"
        }
        val keys = lanes.map { it.first + "\n" + it.second + "\n" + it.third }.toSet()
        ProgressFile.forgetLanes(File(context.filesDir, "sync-progress.json"), keys, null, identity)
        return "已经重置服务器上的这个角色。清掉了 $removed 条。手机上这份还在。"
    }

    /** 只列出聊天对象。不写入档案，也不改进度。 */
    internal fun listOnPhone(source: ChatSource): RoleListing {
        val snapshot = File(context.cacheDir, source.appId + "-list.sqlite")
        return try {
            val captured = streamSnapshot(snapshot, source)
            if (captured.error != null) return RoleListing(captured.error, "", emptyList())
            val account = captured.account ?: return RoleListing("这次没有取得完整记录，已暂停。已经保存的回忆还在。", "", emptyList())
            val database = SQLiteDatabase.openDatabase(snapshot.path, null, SQLiteDatabase.OPEN_READONLY)
            try {
                RoleListing(null, account, source.readConversations(database))
            } finally {
                database.close()
            }
        } catch (_: Exception) {
            RoleListing("这次没有读出聊天对象。已经保存的回忆还在。", "", emptyList())
        } finally {
            cleanup(snapshot)
        }
    }

    private fun uploadParsed(
        destination: SaveDestination,
        account: String,
        snapshot: File,
        source: ChatSource,
        only: Set<String>? = null,
        onScan: ((Long, Long) -> Unit)? = null,
    ): String {
        if (only != null && only.isEmpty()) return "请先勾选要保存的聊天对象。"
        val progressFile = File(context.filesDir, "sync-progress.json")
        val identity = destination.identity()
        val origin = destination.origin
        val loaded = ProgressFile.load(progressFile)
        if (loaded.state == "corrupt") return Protocol.userResult("paused_progress", 0, 0, false)
        val book = loaded.book
        val existing = book.servers[identity]
        val freshPlace = existing == null && (
            book.legacyLanes.isNotEmpty() || book.legacyAnomalies.isNotEmpty() || book.servers.isNotEmpty()
        )
        val destinations = book.servers.toMutableMap()
        val progress = (existing?.lanes ?: emptyMap()).toMutableMap()
        val anomalies = (existing?.anomalies ?: emptyMap()).mapValues { it.value.toMutableMap() }.toMutableMap()
        val receipts = (existing?.receipts ?: emptyList()).toMutableList()
        fun remember() {
            destinations[identity] = ProgressFile.Destination(
                origin,
                progress.toMap(),
                anomalies.mapValues { it.value.toMap() },
                identity,
                receipts.toList(),
            )
            ProgressFile.save(
                progressFile,
                ProgressFile.Book(book.legacyLanes, book.legacyAnomalies, destinations.toMap()),
            )
        }
        if (receipts.isNotEmpty()) {
            val present = try {
                destination.present(receipts.map { it.id })
            } catch (error: SyncProblem) {
                return spoken(error.status, 0, 0, false, anomalies, false)
            }
            val checked = Protocol.reconcileReceipts(progress.toMap(), receipts.toList(), present)
            if (checked.third > 0) {
                progress.clear()
                progress.putAll(checked.first)
                receipts.clear()
                receipts.addAll(checked.second)
                remember()
            }
        }
        var newCount = 0
        var updatedCount = 0
        var missing = false
        var worst = "ok"
        val roleNotes = ArrayList<String>()
        val seen = HashSet<String>()
        val database = SQLiteDatabase.openDatabase(snapshot.path, null, SQLiteDatabase.OPEN_READONLY)
        try {
            val heads = source.readConversations(database)
            var planned = 0L
            for (head in heads) {
                if (only != null && head.id !in only) continue
                if (head.problem.isEmpty()) planned += head.sourceCount.coerceAtLeast(0).toLong()
            }
            var scanned = 0L
            for (head in heads) {
                if (only != null && head.id !in only) continue
                seen.add(head.id)
                if (head.problem.isNotEmpty()) {
                    roleNotes.add(head.name + "：" + head.problem)
                    continue
                }
                try {
                    val key = source.appId + "\n" + account + "\n" + head.id
                    var saved = progress[key] ?: emptyMap()
                    var offset = 0
                    while (true) {
                        val page = source.readPage(database, account, head.id, head.name, offset, PAGE)
                        scanned += page.rawCount.toLong().coerceAtLeast(0L)
                        try {
                            onScan?.invoke(scanned, planned)
                        } catch (_: Exception) {
                        }
                        val step = Protocol.nextPage(offset, page.rawCount, PAGE)
                        offset = step.first
                        if (page.anomalies.isNotEmpty()) {
                            val known = anomalies.getOrPut(key) { mutableMapOf() }
                            known.putAll(page.anomalies)
                            remember()
                        }
                        if (page.messages.any { it.getValue("image_status") == "missing" }) missing = true
                        val pending = Protocol.changes(saved, page.messages)
                        for (batch in Protocol.batches(pending)) {
                            val receipt = try {
                                destination.apply(source.appId, account, head.id, head.name, if (saved.isEmpty()) "full" else "incremental", batch)
                            } catch (error: SyncProblem) {
                                return spoken(error.status, 0, 0, false, anomalies, freshPlace)
                            }
                            val pendingMap = batch.associate { it.getValue("message_id") to it.getValue("fingerprint") }
                            val committed = Protocol.commit(saved, pendingMap, receipt)
                            if (committed.second == "failed") return spoken("failed", 0, 0, false, anomalies, freshPlace)
                            val receiptId = receipt?.get("receipt_id") as? String ?: ""
                            if (committed.second == "ok" && !validArchiveId(receiptId)) {
                                return spoken("parse", 0, 0, false, anomalies, freshPlace)
                            }
                            saved = committed.first
                            progress[key] = saved
                            if (committed.second == "ok") {
                                receipts.add(Protocol.BatchReceipt(receiptId, key, pendingMap))
                                newCount += (receipt?.get("new_count") as? Int) ?: 0
                                updatedCount += (receipt?.get("updated_count") as? Int) ?: 0
                            } else {
                                worst = "partial"
                            }
                            remember()
                        }
                        if (!step.second) break
                    }
                } catch (error: SyncProblem) {
                    throw error
                } catch (_: Exception) {
                    roleNotes.add(head.name + "：这次没有读完。其他聊天对象继续保存。")
                    if (worst == "ok") worst = "partial"
                }
            }
        } finally {
            database.close()
        }
        if (only != null) {
            for (id in only) {
                if (id !in seen) roleNotes.add("有勾选的聊天对象这次没有找到，没有改它已经保存的内容。")
            }
        }
        remember()
        val spokenText = spoken(worst, newCount, updatedCount, missing && worst == "ok", anomalies, freshPlace)
        return if (roleNotes.isEmpty()) spokenText else spokenText + "\n" + roleNotes.joinToString("\n")
    }

    private fun spoken(status: String, newCount: Int, updatedCount: Int, missingImages: Boolean,
                        anomalies: Map<String, Map<String, String>>, freshPlace: Boolean = false): String {
        val count = anomalies.values.sumOf { it.size }
        return Protocol.userResult(status, newCount, updatedCount, missingImages, count, freshPlace)
    }

    /** 地址和口令都填了还不够。服务器在线、口令被接受、并且能读到档案身份，才返回 null。 */
    fun confirmLink(server: String, token: String): String? {
        return try {
            if (server.isBlank() || token.isBlank()) return "还没连接自己的服务器，请先交给 AI 配置"
            if (!Protocol.transportAllowed(server)) {
                return "远程保存必须使用加密的 https 地址。只有本机测试才可以使用 http://127.0.0.1。"
            }
            archiveIdentity(server.trim(), token.trim())
            null
        } catch (error: SyncProblem) {
            Protocol.userResult(error.status, 0, 0, false)
        } catch (_: Exception) {
            Protocol.userResult("failed", 0, 0, false)
        }
    }

    private fun archiveIdentity(server: String, token: String): String {
        try {
            val connection = URL(server.trimEnd('/') + "/api/archive").openConnection() as HttpURLConnection
            connection.connectTimeout = 20000
            connection.readTimeout = 20000
            connection.requestMethod = "GET"
            connection.setRequestProperty("Authorization", "Bearer $token")
            if (connection.responseCode != 200) throw SyncProblem("server")
            val receipt = try {
                JSONObject(connection.inputStream.bufferedReader().readText())
            } catch (_: Exception) {
                throw SyncProblem("parse")
            }
            val identity = receipt.optString("archive_id")
            if (!receipt.optBoolean("ok") || !validArchiveId(identity)) throw SyncProblem("parse")
            return identity
        } catch (error: SyncProblem) {
            throw error
        } catch (_: java.net.SocketTimeoutException) {
            throw SyncProblem("network")
        } catch (_: java.net.ConnectException) {
            throw SyncProblem("network")
        } catch (_: java.net.UnknownHostException) {
            throw SyncProblem("network")
        } catch (_: java.io.IOException) {
            throw SyncProblem("network")
        }
    }

    private fun validArchiveId(value: String): Boolean {
        if (value.length != 64) return false
        return value.all { it in '0'..'9' || it in 'a'..'f' }
    }

    private fun post(server: String, token: String, appId: String, account: String, role: String, roleName: String,
                      mode: String, pending: List<Map<String, String>>): Map<String, Any?>? {
        try {
            val messages = org.json.JSONArray()
            pending.forEach { item ->
                messages.put(JSONObject()
                    .put("message_id", item.getValue("message_id"))
                    .put("sender", item.getValue("sender"))
                    .put("sent_at", item.getValue("sent_at"))
                    .put("text", item.getValue("text"))
                    .put("fingerprint", item.getValue("fingerprint"))
                    .put("image_status", item.getValue("image_status"))
                    .put("image_sha", "")
                    .put("image_hex", ""))
            }
            val body = JSONObject()
                .put("app_id", appId)
                .put("account_id", account)
                .put("role_id", role)
                .put("role_name", roleName)
                .put("mode", mode)
                .put("messages", messages)
            val connection = URL(server.trimEnd('/') + "/api/sync").openConnection() as HttpURLConnection
            connection.connectTimeout = 20000
            connection.readTimeout = 20000
            connection.requestMethod = "POST"
            connection.setRequestProperty("Authorization", "Bearer $token")
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            connection.doOutput = true
            connection.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            if (connection.responseCode != 200) throw SyncProblem("server")
            val text = connection.inputStream.bufferedReader().readText()
            val receipt = try {
                JSONObject(text)
            } catch (_: Exception) {
                throw SyncProblem("parse")
            }
            if (!receipt.optBoolean("ok")) return null
            val acked = receipt.getJSONArray("acked_ids")
            return mapOf(
                "ok" to true,
                "acked_ids" to List(acked.length()) { acked.getString(it) },
                "new_count" to receipt.optInt("new_count"),
                "updated_count" to receipt.optInt("updated_count"),
                "receipt_id" to receipt.optString("receipt_id"),
            )
        } catch (error: SyncProblem) {
            throw error
        } catch (_: java.net.SocketTimeoutException) {
            throw SyncProblem("network")
        } catch (_: java.net.ConnectException) {
            throw SyncProblem("network")
        } catch (_: java.net.UnknownHostException) {
            throw SyncProblem("network")
        } catch (error: java.io.IOException) {
            val detail = error.message ?: ""
            if ("ENOSPC" in detail || "No space" in detail) throw SyncProblem("space")
            throw SyncProblem("network")
        }
    }

    private fun confirmedReceipts(server: String, token: String, ids: List<String>): Set<String> {
        val present = mutableSetOf<String>()
        var start = 0
        try {
            while (start < ids.size) {
                val end = minOf(start + 10000, ids.size)
                val requested = JSONArray()
                ids.subList(start, end).forEach { requested.put(it) }
                val connection = URL(server.trimEnd('/') + "/api/receipts").openConnection() as HttpURLConnection
                connection.connectTimeout = 20000
                connection.readTimeout = 20000
                connection.requestMethod = "POST"
                connection.setRequestProperty("Authorization", "Bearer $token")
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                connection.doOutput = true
                connection.outputStream.use { it.write(JSONObject().put("receipt_ids", requested).toString().toByteArray(Charsets.UTF_8)) }
                if (connection.responseCode != 200) throw SyncProblem("server")
                val body = try {
                    JSONObject(connection.inputStream.bufferedReader().readText())
                } catch (_: Exception) {
                    throw SyncProblem("parse")
                }
                if (!body.optBoolean("ok")) throw SyncProblem("parse")
                val found = body.optJSONArray("present") ?: throw SyncProblem("parse")
                for (index in 0 until found.length()) present.add(found.getString(index))
                start = end
            }
            return present
        } catch (error: SyncProblem) {
            throw error
        } catch (_: java.net.SocketTimeoutException) {
            throw SyncProblem("network")
        } catch (_: java.net.ConnectException) {
            throw SyncProblem("network")
        } catch (_: java.net.UnknownHostException) {
            throw SyncProblem("network")
        } catch (error: java.io.IOException) {
            val detail = error.message ?: ""
            if ("ENOSPC" in detail || "No space" in detail) throw SyncProblem("space")
            throw SyncProblem("network")
        }
    }

    private fun copyExact(input: InputStream, target: File, length: Long, onDelta: ((Long) -> Unit)? = null) {
        FileOutputStream(target).use { out ->
            val buffer = ByteArray(256 * 1024)
            var remaining = length
            var pending = 0L
            while (remaining > 0) {
                val count = input.read(buffer, 0, minOf(buffer.size.toLong(), remaining).toInt())
                if (count <= 0) error("SNAPSHOT_SHORT")
                out.write(buffer, 0, count)
                remaining -= count
                pending += count
                if (onDelta != null && (pending >= 512L * 1024L || remaining == 0L)) {
                    onDelta(pending)
                    pending = 0L
                }
            }
            out.fd.sync()
        }
    }

    private fun readLine(input: InputStream, limit: Int): String? {
        val raw = ByteArray(limit + 1)
        var used = 0
        while (used <= limit) {
            val next = input.read()
            if (next < 0) return null
            if (next == 10) return String(raw, 0, used, Charsets.US_ASCII)
            raw[used++] = next.toByte()
        }
        return null
    }

    private fun readTrailer(input: InputStream): String {
        val raw = ByteArray(256)
        var used = 0
        while (used < raw.size && "OSS_COLD_CONFIRMED" !in String(raw, 0, used, Charsets.US_ASCII)) {
            val count = input.read(raw, used, minOf(80, raw.size - used))
            if (count <= 0) break
            used += count
        }
        return String(raw, 0, used, Charsets.US_ASCII)
    }

    private fun fail(process: Process, target: File, errors: StringBuilder, message: String, code: String? = null): ColdCapture {
        process.destroyForcibly()
        cleanup(target)
        val known = paused(errors)
        val shown = if ("SOURCE_STILL_OPEN" in errors || "SOURCE_APP_CHANGED" in errors) known else message
        return ColdCapture(null, shown, code ?: marker(errors))
    }

    private fun marker(errors: StringBuilder): String? {
        val text = errors.toString()
        val tokens = arrayOf(
            "SOURCE_STILL_OPEN", "SOURCE_APP_CHANGED", "SOURCE_NOT_FOUND", "SOURCE_AMBIGUOUS",
            "SOURCE_CHANGED", "SOURCE_SIZE_OUT_OF_RANGE", "SOURCE_FILE_INVALID", "SOURCE_STAT_FAILED",
            "SOURCE_STREAM_FAILED", "PROCESS_STATE_UNKNOWN", "PACKAGE_UNVERIFIED", "UNEXPECTED_ARGUMENTS",
            "ROOT_NOT_AUTHORIZED",
        )
        return tokens.firstOrNull { it in text }
    }

    private fun timeout(process: Process, target: File): ColdCapture {
        process.destroyForcibly()
        cleanup(target)
        return ColdCapture(null, Protocol.userResult("timeout", 0, 0, false))
    }

    private fun paused(errors: StringBuilder): String {
        val text = errors.toString()
        if ("SOURCE_STILL_OPEN" in text) return "请先退出聊天软件，再点击继续。"
        if ("SOURCE_APP_CHANGED" in text) return "这个聊天软件更新后暂时无法读取，之前保存的回忆还在。"
        if ("ROOT_NOT_AUTHORIZED" in text) return "还没有获得 ROOT 权限。请先允许记忆共生使用 ROOT，再试一次。"
        return "这次没有取得完整记录，已暂停。已经保存的回忆还在。"
    }

    private fun cleanup(snapshot: File) {
        listOf("", "-wal", "-shm", "-journal").forEach { File(snapshot.path + it).delete() }
    }

    private class SyncProblem(val status: String) : Exception()

    private companion object {
        const val PAGE = 80
    }
}

internal data class ColdCapture(val account: String?, val error: String?, val code: String? = null)

internal data class RoleListing(val error: String?, val account: String, val heads: List<ConversationHead>)

/** 进度文件先写临时文件，再原子替换。旧版进度留在 legacy，不套到新的服务器上。 */
internal object ProgressFile {
    fun load(file: File): Loaded {
        val backup = File(file.path + ".bak")
        if (!file.isFile && !backup.isFile) return Loaded(emptyBook(), "empty")
        parse(file)?.let { return Loaded(it, "ok") }
        val restored = parse(backup)
        if (restored != null) {
            save(file, restored, keepBackup = false)
            return Loaded(restored, "restored")
        }
        return Loaded(emptyBook(), "corrupt")
    }

    fun forgetLanes(file: File, keys: Set<String>, origin: String?, archiveId: String? = null) {
        if (keys.isEmpty()) return
        val loaded = load(file)
        if (loaded.state == "corrupt" || loaded.state == "empty") return
        val book = loaded.book
        fun strip(map: Map<String, Map<String, String>>) = map.filterKeys { it !in keys }
        val local = origin == null || origin == "phone-local"
        save(
            file,
            Book(
                if (local && archiveId == null) strip(book.legacyLanes) else book.legacyLanes,
                if (local && archiveId == null) strip(book.legacyAnomalies) else book.legacyAnomalies,
                book.servers.mapValues { (_, dest) ->
                    val match = when {
                        archiveId != null -> dest.archiveId == archiveId || (dest.archiveId.isEmpty() && dest.origin != "phone-local")
                        origin != null -> dest.origin == origin
                        else -> true
                    }
                    if (!match) dest else dest.copy(
                        lanes = strip(dest.lanes),
                        anomalies = strip(dest.anomalies),
                        receipts = dest.receipts.filter { it.lane !in keys },
                    )
                },
            ),
        )
    }

    fun save(file: File, book: Book, keepBackup: Boolean = true) {
        val legacy = JSONObject()
            .put("lanes", nested(book.legacyLanes))
            .put("anomalies", nested(book.legacyAnomalies))
        val servers = JSONObject()
        book.servers.forEach { (identity, destination) ->
            servers.put(identity, JSONObject()
                .put("origin", destination.origin)
                .put("archive_id", destination.archiveId)
                .put("lanes", nested(destination.lanes))
                .put("anomalies", nested(destination.anomalies))
                .put("receipts", receiptArray(destination.receipts)))
        }
        val temporary = File(file.path + ".tmp")
        FileOutputStream(temporary).use { out ->
            out.write(JSONObject()
                .put("version", 2)
                .put("legacy", legacy)
                .put("servers", servers)
                .toString()
                .toByteArray())
            out.fd.sync()
        }
        if (keepBackup && file.isFile && parse(file) != null) {
            val backupTmp = File(file.path + ".bak.tmp")
            FileInputStream(file).use { input ->
                FileOutputStream(backupTmp).use { out ->
                    input.copyTo(out)
                    out.fd.sync()
                }
            }
            replace(backupTmp, File(file.path + ".bak"))
        }
        replace(temporary, file)
    }

    private fun parse(file: File): Book? {
        if (!file.isFile) return null
        return try {
            val root = JSONObject(file.readText())
            if (root.optInt("version") == 2) {
                val legacy = root.optJSONObject("legacy")
                val servers = root.getJSONObject("servers")
                Book(
                    lanesOf(legacy?.optJSONObject("lanes")),
                    lanesOf(legacy?.optJSONObject("anomalies")),
                    servers.keys().asSequence().associateWith { identity ->
                        val item = servers.getJSONObject(identity)
                        Destination(
                            item.getString("origin"),
                            lanesOf(item.getJSONObject("lanes")),
                            lanesOf(item.optJSONObject("anomalies")),
                            item.optString("archive_id"),
                            receiptsOf(item) ?: return null,
                        )
                    },
                )
            } else if (root.has("lanes")) {
                Book(lanesOf(root.getJSONObject("lanes")), lanesOf(root.optJSONObject("anomalies")), emptyMap())
            } else {
                null
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun lanesOf(node: JSONObject?): Map<String, Map<String, String>> {
        if (node == null) return emptyMap()
        return node.keys().asSequence().associateWith { key ->
            val lane = node.getJSONObject(key)
            lane.keys().asSequence().associateWith { lane.getString(it) }
        }
    }

    private fun nested(values: Map<String, Map<String, String>>): JSONObject {
        val node = JSONObject()
        values.forEach { (key, lane) -> node.put(key, JSONObject(lane)) }
        return node
    }

    private fun receiptArray(receipts: List<Protocol.BatchReceipt>): JSONArray {
        val array = JSONArray()
        receipts.forEach { item ->
            array.put(JSONObject()
                .put("id", item.id)
                .put("lane", item.lane)
                .put("items", JSONObject(item.items)))
        }
        return array
    }

    private fun receiptsOf(item: JSONObject): List<Protocol.BatchReceipt>? {
        val array = item.optJSONArray("receipts") ?: return emptyList()
        val parsed = mutableListOf<Protocol.BatchReceipt>()
        for (index in 0 until array.length()) {
            val row = array.optJSONObject(index) ?: return null
            val id = row.optString("id")
            val lane = if (row.has("lane")) row.optString("lane") else return null
            val recorded = row.optJSONObject("items") ?: return null
            if (!credentialOk(id)) return null
            val pairs = mutableMapOf<String, String>()
            val keys = recorded.keys()
            while (keys.hasNext()) {
                val key = keys.next()
                pairs[key] = recorded.getString(key)
            }
            parsed.add(Protocol.BatchReceipt(id, lane, pairs))
        }
        return parsed
    }

    private fun credentialOk(value: String): Boolean {
        if (value.length != 64) return false
        return value.all { it in '0'..'9' || it in 'a'..'f' }
    }

    private fun emptyBook() = Book(emptyMap(), emptyMap(), emptyMap())

    private fun replace(from: File, to: File) {
        try {
            Files.move(from.toPath(), to.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
        } catch (_: AtomicMoveNotSupportedException) {
            Files.move(from.toPath(), to.toPath(), StandardCopyOption.REPLACE_EXISTING)
        }
    }

    data class Destination(
        val origin: String,
        val lanes: Map<String, Map<String, String>>,
        val anomalies: Map<String, Map<String, String>>,
        val archiveId: String = "",
        val receipts: List<Protocol.BatchReceipt> = emptyList(),
    )

    data class Book(
        val legacyLanes: Map<String, Map<String, String>>,
        val legacyAnomalies: Map<String, Map<String, String>>,
        val servers: Map<String, Destination>,
    )

    data class Loaded(val book: Book, val state: String)
}
