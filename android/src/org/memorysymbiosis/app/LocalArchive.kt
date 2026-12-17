package org.memorysymbiosis.app

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import org.json.JSONObject
import java.io.Closeable
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.zip.ZipEntry
import java.util.zip.ZipInputStream
import java.util.zip.ZipOutputStream

/** 手机本机档案。表结构、指纹和回执与服务器档案一致，不上传。 */
class LocalArchive private constructor(private val db: SQLiteDatabase) : Closeable {
    fun archiveId(): String {
        db.rawQuery("SELECT value FROM meta WHERE key='archive_id'", null).use { cursor ->
            if (cursor.moveToFirst()) {
                val value = cursor.getString(0) ?: ""
                if (value.length == 64 && value.all { it in '0'..'9' || it in 'a'..'f' }) return value
            }
        }
        val identity = hex(randomBytes(32))
        db.execSQL(
            "INSERT INTO meta(key, value) VALUES('archive_id', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            arrayOf(identity),
        )
        return identity
    }

    fun presentReceipts(ids: List<String>): Set<String> {
        if (ids.isEmpty()) return emptySet()
        val found = mutableSetOf<String>()
        ids.chunked(200).forEach { part ->
            val marks = part.joinToString(",") { "?" }
            db.rawQuery("SELECT receipt_id FROM sync_receipts WHERE receipt_id IN ($marks)", part.toTypedArray()).use { cursor ->
                while (cursor.moveToNext()) found.add(cursor.getString(0))
            }
        }
        return found
    }

    fun applyBatch(appId: String, account: String, role: String, roleName: String, mode: String,
                    batch: List<Map<String, String>>): Map<String, Any?> {
        val receiptId = hex(randomBytes(32))
        val acked = mutableListOf<String>()
        var newCount = 0
        var updatedCount = 0
        var duplicateCount = 0
        db.beginTransaction()
        try {
            for (item in batch) {
                val messageId = item.getValue("message_id")
                val sender = item.getValue("sender")
                val sentAt = item.getValue("sent_at")
                val text = item.getValue("text")
                val fingerprint = item.getValue("fingerprint")
                val imageStatus = item["image_status"] ?: "none"
                val imageHex = item["image_hex"] ?: ""
                val imageSha = item["image_sha"] ?: ""
                if (sender != "me" && sender != "companion") error("FINGERPRINT")
                if (imageStatus !in setOf("none", "present", "missing")) error("FINGERPRINT")
                val bytes = if (imageStatus == "present") hexToBytes(imageHex) else null
                if (imageStatus == "present" && (bytes == null || bytes.isEmpty() || imageSha.isEmpty())) error("IMAGE_REQUIRED")
                val digest = if (bytes != null) sha256(bytes) else ""
                if (imageStatus == "present" && digest != imageSha) error("FINGERPRINT")
                val expected = Protocol.fingerprint(messageId, sender, sentAt, text, imageStatus, if (imageStatus == "present") imageSha else "")
                if (expected != fingerprint) error("FINGERPRINT")
                if (bytes != null) {
                    db.execSQL("INSERT INTO media(sha, bytes) VALUES(?, ?) ON CONFLICT(sha) DO NOTHING", arrayOf(imageSha, bytes))
                }
                var existing: String? = null
                db.rawQuery(
                    "SELECT fingerprint FROM messages WHERE app_id=? AND account_id=? AND role_id=? AND message_id=?",
                    arrayOf(appId, account, role, messageId),
                ).use { cursor ->
                    if (cursor.moveToFirst()) existing = cursor.getString(0)
                }
                if (existing == fingerprint) {
                    duplicateCount += 1
                } else if (existing != null) {
                    db.execSQL(
                        "INSERT INTO revisions(app_id, account_id, role_id, message_id, old_fingerprint, new_fingerprint) VALUES(?, ?, ?, ?, ?, ?)",
                        arrayOf(appId, account, role, messageId, existing, fingerprint),
                    )
                    db.execSQL(
                        """UPDATE messages SET sender=?, sent_at=?, text=?, fingerprint=?, image_status=?, image_sha=?, role_name=?
                           WHERE app_id=? AND account_id=? AND role_id=? AND message_id=?""",
                        arrayOf(sender, sentAt, text, fingerprint, imageStatus, imageSha, roleName, appId, account, role, messageId),
                    )
                    updatedCount += 1
                } else {
                    db.execSQL(
                        """INSERT INTO messages(app_id, account_id, role_id, role_name, message_id, sender, sent_at, text,
                           fingerprint, image_status, image_sha) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        arrayOf(appId, account, role, roleName, messageId, sender, sentAt, text, fingerprint, imageStatus, imageSha),
                    )
                    newCount += 1
                }
                acked.add(messageId)
            }
            db.execSQL(
                """INSERT INTO sync_log(app_id, account_id, role_id, mode, new_count, updated_count, duplicate_count, product_version)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
                arrayOf<Any>(appId, account, role, mode, newCount, updatedCount, duplicateCount, Protocol.PRODUCT_VERSION),
            )
            db.execSQL("INSERT INTO sync_receipts(receipt_id) VALUES(?)", arrayOf(receiptId))
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
        return mapOf(
            "ok" to true,
            "acked_ids" to acked,
            "new_count" to newCount,
            "updated_count" to updatedCount,
            "duplicate_count" to duplicateCount,
            "receipt_id" to receiptId,
        )
    }

    /** 只删除勾选角色已经保存在手机上的聊天。不读取正文。 */
    fun forget(lanes: List<Triple<String, String, String>>): Int {
        var removed = 0
        db.beginTransaction()
        try {
            for ((appId, account, role) in lanes) {
                if (appId.isEmpty() || account.isEmpty() || role.isEmpty()) continue
                db.compileStatement(
                    "DELETE FROM revisions WHERE app_id=? AND account_id=? AND role_id=?",
                ).use {
                    it.bindString(1, appId)
                    it.bindString(2, account)
                    it.bindString(3, role)
                    it.executeUpdateDelete()
                }
                removed += db.compileStatement(
                    "DELETE FROM messages WHERE app_id=? AND account_id=? AND role_id=?",
                ).use {
                    it.bindString(1, appId)
                    it.bindString(2, account)
                    it.bindString(3, role)
                    it.executeUpdateDelete()
                }
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
        return removed
    }

    fun lanes(): List<LaneCard> {
        val found = mutableListOf<LaneCard>()
        db.rawQuery(
            """SELECT app_id, account_id, role_id, MAX(role_name), COUNT(*) AS total
               FROM messages GROUP BY app_id, account_id, role_id ORDER BY MAX(role_name)""",
            null,
        ).use { cursor ->
            while (cursor.moveToNext()) {
                found.add(LaneCard(
                    cursor.getString(0),
                    cursor.getString(1),
                    cursor.getString(2),
                    cursor.getString(3),
                    cursor.getInt(4),
                ))
            }
        }
        return found
    }

    fun page(appId: String, account: String, role: String, beforeSent: String, beforeId: String, byName: Boolean = false): LanePage {
        val args = mutableListOf<String>(appId, account, role)
        val column = if (byName) "role_name" else "role_id"
        var where = "app_id=? AND account_id=? AND $column=?"
        if (beforeSent.isNotEmpty()) {
            where += " AND (sent_at < ? OR (sent_at = ? AND message_id < ?))"
            args.add(beforeSent)
            args.add(beforeSent)
            args.add(beforeId)
        }
        args.add((PAGE + 1).toString())
        val rows = mutableListOf<SavedMessage>()
        db.rawQuery(
            "SELECT message_id, sender, sent_at, text, image_status, image_sha, role_name, role_id FROM messages WHERE $where ORDER BY sent_at DESC, message_id DESC LIMIT ?",
            args.toTypedArray(),
        ).use { cursor ->
            while (cursor.moveToNext()) {
                val status = cursor.getString(4) ?: "none"
                val sha = cursor.getString(5) ?: ""
                val bytes = if (status == "present" && sha.isNotEmpty()) media(sha) else null
                val image = when {
                    status == "none" -> "none"
                    status == "present" && bytes != null && bytes.isNotEmpty() -> "shown"
                    else -> "missing"
                }
                val id = cursor.getString(0)
                rows.add(SavedMessage(
                    id,
                    cursor.getString(1) ?: "companion",
                    cursor.getString(2) ?: "",
                    cursor.getString(3) ?: "",
                    image,
                    bytes,
                    revised(appId, account, cursor.getString(7) ?: role, id),
                    cursor.getString(6) ?: role,
                ))
            }
        }
        val earlier = rows.size > PAGE
        val kept = rows.take(PAGE).asReversed()
        return LanePage(kept, earlier)
    }

    fun messageCount(): Int {
        db.rawQuery("SELECT COUNT(*) FROM messages", null).use { cursor ->
            return if (cursor.moveToFirst()) cursor.getInt(0) else 0
        }
    }

    private fun media(sha: String): ByteArray? {
        db.rawQuery("SELECT bytes FROM media WHERE sha=?", arrayOf(sha)).use { cursor ->
            if (!cursor.moveToFirst()) return null
            return cursor.getBlob(0)
        }
    }

    private fun revised(appId: String, account: String, role: String, messageId: String): Boolean {
        db.rawQuery(
            "SELECT 1 FROM revisions WHERE app_id=? AND account_id=? AND role_id=? AND message_id=? LIMIT 1",
            arrayOf(appId, account, role, messageId),
        ).use { cursor -> return cursor.moveToFirst() }
    }

    fun exportChat(
        output: java.io.OutputStream,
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
    ): ChatExport.Result {
        return ChatExport.write(db, output, kind, appId, accountId, roleId, allLanes, onProgress, roleIds, lanes, already, written)
    }

    /** 只数条数，不读取聊天正文。 */
    fun countForExport(allLanes: Boolean, lanes: List<Triple<String, String, String>>?): Int {
        if (!allLanes && lanes.isNullOrEmpty()) return 0
        val args = ArrayList<String>()
        val where = if (allLanes) {
            ""
        } else {
            lanes?.forEach {
                args.add(it.first)
                args.add(it.second)
                args.add(it.third)
            }
            "WHERE " + lanes!!.joinToString(" OR ") { "(app_id=? AND account_id=? AND role_id=?)" }
        }
        db.rawQuery(
            "SELECT COUNT(*) FROM messages $where",
            if (args.isEmpty()) null else args.toTypedArray(),
        ).use { cursor ->
            return if (cursor.moveToFirst()) cursor.getInt(0) else 0
        }
    }

    override fun close() {
        db.close()
    }

    data class LaneCard(val appId: String, val accountId: String, val roleId: String, val roleName: String, val total: Int)
    data class SavedMessage(
        val messageId: String,
        val sender: String,
        val sentAt: String,
        val text: String,
        val image: String,
        val imageBytes: ByteArray?,
        val revised: Boolean,
        val roleName: String,
    )
    data class LanePage(val messages: List<SavedMessage>, val hasEarlier: Boolean)

    companion object {
        const val PAGE = 50
        private const val BACKUP_KIND = "memory-symbiosis-backup"

        private fun hex64(value: String): Boolean {
            if (value.length != 64) return false
            for (ch in value) {
                if (ch !in '0'..'9' && ch !in 'a'..'f') return false
            }
            return true
        }

        fun file(context: Context) = File(context.filesDir, "local-archive.sqlite")

        fun open(context: Context): LocalArchive {
            return try {
                openFile(file(context))
            } catch (error: Exception) {
                android.util.Log.i("MsOssLocal", "open " + error.javaClass.simpleName + " " + (error.message ?: "").take(240))
                throw error
            }
        }

        fun openFile(file: File): LocalArchive {
            file.parentFile?.mkdirs()
            val db = SQLiteDatabase.openOrCreateDatabase(file, null)
            db.rawQuery("PRAGMA busy_timeout=30000", null).close()
            ensureSchema(db)
            return LocalArchive(db)
        }

        fun appLabel(appId: String): String = when (appId) {
            "eve" -> "EVE"
            "fixture-companion" -> "测试用聊天软件"
            "fixture-chat" -> "虚构测试"
            else -> "其他聊天软件"
        }

        fun viewSummary(context: Context): String {
            if (!file(context).isFile) return "还没有保存在手机上的回忆。"
            open(context).use { archive ->
                val cards = archive.lanes()
                if (cards.isEmpty()) return "还没有保存在手机上的回忆。"
                val parts = cards.joinToString("；") { card ->
                    "${appLabel(card.appId)}，账号 ${card.accountId}，${card.roleName}，${card.total} 条"
                }
                return "本地回忆：$parts。已按聊天软件、账号和角色列出。"
            }
        }

        fun exportTo(context: Context, output: java.io.OutputStream) {
            val archive = file(context)
            if (!archive.isFile) error("EMPTY")
            val progress = File(context.filesDir, "sync-progress.json")
            val snapshot = File(context.cacheDir, "local-export.sqlite")
            snapshot.delete()
            open(context).use { live ->
                live.db.rawQuery("PRAGMA wal_checkpoint(TRUNCATE)", null).close()
            }
            archive.copyTo(snapshot, overwrite = true)
            val manifest = JSONObject()
                .put("kind", BACKUP_KIND)
                .put("schema", 3)
                .put("product_version", Protocol.PRODUCT_VERSION)
                .toString()
            val progressBytes = if (progress.isFile) {
                progress.readBytes()
            } else {
                """{"version":2,"legacy":{"lanes":{},"anomalies":{}},"servers":{}}""".toByteArray()
            }
            ZipOutputStream(output).use { zip ->
                zip.putNextEntry(ZipEntry("manifest.json"))
                zip.write(manifest.toByteArray())
                zip.closeEntry()
                zip.putNextEntry(ZipEntry("archive.sqlite"))
                snapshot.inputStream().use { it.copyTo(zip) }
                zip.closeEntry()
                zip.putNextEntry(ZipEntry("sync-progress.json"))
                zip.write(progressBytes)
                zip.closeEntry()
            }
            snapshot.delete()
        }

        fun readOnlyIdentity(file: File): String {
            if (!file.isFile || file.length() < 512) error("BACKUP_SHAPE")
            val db = SQLiteDatabase.openDatabase(file.path, null, SQLiteDatabase.OPEN_READONLY)
            try {
                db.rawQuery("PRAGMA integrity_check", null).use { cursor ->
                    if (!cursor.moveToFirst() || cursor.getString(0) != "ok" || cursor.moveToNext()) error("BACKUP_SHAPE")
                }
                val tables = mutableSetOf<String>()
                db.rawQuery("SELECT name FROM sqlite_master WHERE type='table'", null).use { cursor ->
                    while (cursor.moveToNext()) tables.add(cursor.getString(0))
                }
                if (!tables.containsAll(listOf("meta", "messages", "revisions", "media", "sync_log", "sync_receipts"))) {
                    error("BACKUP_SHAPE")
                }
                val columns = mutableSetOf<String>()
                db.rawQuery("PRAGMA table_info(messages)", null).use { cursor ->
                    while (cursor.moveToNext()) columns.add(cursor.getString(1))
                }
                if (!columns.containsAll(listOf(
                    "app_id", "account_id", "role_id", "role_name", "message_id", "sender", "sent_at",
                    "text", "fingerprint", "image_status", "image_sha",
                ))) error("BACKUP_SHAPE")
                var version = ""
                var identity = ""
                db.rawQuery("SELECT value FROM meta WHERE key='schema_version'", null).use { cursor ->
                    if (cursor.moveToFirst()) version = cursor.getString(0) ?: ""
                }
                db.rawQuery("SELECT value FROM meta WHERE key='archive_id'", null).use { cursor ->
                    if (cursor.moveToFirst()) identity = cursor.getString(0) ?: ""
                }
                if (version != "3" || !hex64(identity)) error("BACKUP_SHAPE")
                return identity
            } finally {
                db.close()
            }
        }

        fun restoreFrom(context: Context, input: java.io.InputStream): String {
            val folder = File(context.cacheDir, "local-restore")
            folder.deleteRecursively()
            folder.mkdirs()
            try {
                val allowed = setOf("manifest.json", "archive.sqlite", "sync-progress.json")
                val written = mutableSetOf<String>()
                ZipInputStream(input).use { zip ->
                    while (true) {
                        val entry = zip.nextEntry ?: break
                        val name = entry.name
                        if (name !in allowed || entry.isDirectory) error("BACKUP_SHAPE")
                        val target = File(folder, name)
                        FileOutputStream(target).use { out ->
                            val buffer = ByteArray(64 * 1024)
                            var total = 0L
                            while (true) {
                                val count = zip.read(buffer)
                                if (count < 0) break
                                total += count
                                if (total > 512L * 1024 * 1024) error("BACKUP_TOO_LARGE")
                                out.write(buffer, 0, count)
                            }
                        }
                        written.add(name)
                    }
                }
                if (written != allowed) error("BACKUP_SHAPE")
                val manifest = JSONObject(File(folder, "manifest.json").readText())
                if (manifest.optString("kind") != BACKUP_KIND || manifest.optInt("schema") != 3) error("BACKUP_SHAPE")
                val extracted = File(folder, "archive.sqlite")
                val identity = readOnlyIdentity(extracted)
                inspectProgress(File(folder, "sync-progress.json").readBytes())
                val incomingArchive = File(context.filesDir, "local-archive.sqlite.incoming")
                val incomingProgress = File(context.filesDir, "sync-progress.json.incoming")
                extracted.copyTo(incomingArchive, overwrite = true)
                File(folder, "sync-progress.json").copyTo(incomingProgress, overwrite = true)
                if (readOnlyIdentity(incomingArchive) != identity) error("BACKUP_SHAPE")
                commitPair(file(context), File(context.filesDir, "sync-progress.json"), incomingArchive, incomingProgress)
                return identity
            } finally {
                folder.deleteRecursively()
            }
        }

        fun backupRoundTrip(context: Context): String {
            val live = file(context)
            if (!live.isFile) return "还没有可以备份的回忆。"
            val before = open(context).use { it.messageCount() }
            val identity = open(context).use { it.archiveId() }
            val zip = File(context.cacheDir, "local-backup-check.zip")
            zip.outputStream().use { exportTo(context, it) }
            val scratch = File(context.cacheDir, "local-backup-scratch")
            scratch.deleteRecursively()
            scratch.mkdirs()
            val restored = File(scratch, "archive.sqlite")
            ZipInputStream(zip.inputStream()).use { input ->
                while (true) {
                    val entry = input.nextEntry ?: break
                    if (entry.name != "archive.sqlite") continue
                    FileOutputStream(restored).use { out -> input.copyTo(out) }
                }
            }
            val afterId = readOnlyIdentity(restored)
            val after = readonlyCount(restored)
            if (afterId != identity || after != before) return "备份核对没有通过。手机上的回忆没有改动。"
            zip.delete()
            scratch.deleteRecursively()
            return "备份核对通过。手机上有 $before 条，恢复副本也是 $before 条，档案身份相同。"
        }

        fun storedCount(context: Context): Int {
            val live = file(context)
            if (!live.isFile) return 0
            return readonlyCount(live)
        }

        private fun readonlyCount(file: File): Int {
            val db = SQLiteDatabase.openDatabase(file.path, null, SQLiteDatabase.OPEN_READONLY)
            try {
                db.rawQuery("SELECT COUNT(*) FROM messages", null).use { cursor ->
                    return if (cursor.moveToFirst()) cursor.getInt(0) else 0
                }
            } finally {
                db.close()
            }
        }

        private fun inspectProgress(raw: ByteArray) {
            val book = try {
                JSONObject(String(raw, Charsets.UTF_8))
            } catch (_: Exception) {
                error("BACKUP_SHAPE")
            }
            if (book.optInt("version") == 2 && book.has("version")) {
                val legacy = book.optJSONObject("legacy") ?: error("BACKUP_SHAPE")
                val servers = book.optJSONObject("servers") ?: error("BACKUP_SHAPE")
                stringMaps(legacy.optJSONObject("lanes"))
                stringMaps(legacy.optJSONObject("anomalies"))
                val keys = servers.keys()
                while (keys.hasNext()) {
                    val destination = servers.optJSONObject(keys.next()) ?: error("BACKUP_SHAPE")
                    if (destination.opt("origin") !is String) error("BACKUP_SHAPE")
                    val claimed = if (destination.has("archive_id")) destination.optString("archive_id") else ""
                    if (claimed.isNotEmpty() && !hex64(claimed)) error("BACKUP_SHAPE")
                    stringMaps(destination.optJSONObject("lanes"))
                    stringMaps(destination.optJSONObject("anomalies"))
                    val receipts = if (destination.has("receipts")) destination.optJSONArray("receipts") ?: error("BACKUP_SHAPE") else org.json.JSONArray()
                    for (index in 0 until receipts.length()) {
                        val item = receipts.optJSONObject(index) ?: error("BACKUP_SHAPE")
                        if (!hex64(item.optString("id")) || item.opt("lane") !is String) error("BACKUP_SHAPE")
                        val pairs = item.optJSONObject("items") ?: error("BACKUP_SHAPE")
                        val names = pairs.keys()
                        while (names.hasNext()) {
                            val key = names.next()
                            if (pairs.opt(key) !is String) error("BACKUP_SHAPE")
                        }
                    }
                }
                return
            }
            if (book.opt("product_version") is String && book.optJSONObject("lanes") != null) {
                val lanes = book.getJSONObject("lanes")
                val names = lanes.keys()
                while (names.hasNext()) {
                    val value = lanes.optJSONObject(names.next()) ?: error("BACKUP_SHAPE")
                    val fingerprints = value.optJSONObject("fingerprints") ?: error("BACKUP_SHAPE")
                    val ids = fingerprints.keys()
                    while (ids.hasNext()) {
                        if (fingerprints.opt(ids.next()) !is String) error("BACKUP_SHAPE")
                    }
                }
                return
            }
            val lanes = book.optJSONObject("lanes")
            if (lanes != null && !book.has("version")) {
                stringMaps(lanes)
                stringMaps(book.optJSONObject("anomalies") ?: org.json.JSONObject())
                return
            }
            error("BACKUP_SHAPE")
        }

        private fun stringMaps(node: org.json.JSONObject?) {
            if (node == null) error("BACKUP_SHAPE")
            val names = node.keys()
            while (names.hasNext()) {
                val lane = node.optJSONObject(names.next()) ?: error("BACKUP_SHAPE")
                val keys = lane.keys()
                while (keys.hasNext()) {
                    if (lane.opt(keys.next()) !is String) error("BACKUP_SHAPE")
                }
            }
        }

        private fun commitPair(archive: File, progress: File, incomingArchive: File, incomingProgress: File) {
            val archiveKeep = File(archive.path + ".keeping")
            val progressKeep = File(progress.path + ".keeping")
            val hadArchive = archive.exists()
            val hadProgress = progress.exists()
            if (hadArchive) archive.copyTo(archiveKeep, overwrite = true)
            if (hadProgress) progress.copyTo(progressKeep, overwrite = true)
            val sidecars = listOf("-wal", "-shm", "-journal").map { File(archive.path + it) }
            val sidecarKeeps = sidecars.map { live ->
                val kept = File(live.path + ".keeping")
                if (live.exists()) live.copyTo(kept, overwrite = true)
                kept
            }
            var swappedArchive = false
            var swappedProgress = false
            try {
                moveOnto(incomingArchive, archive)
                swappedArchive = true
                sidecars.forEach { it.delete() }
                moveOnto(incomingProgress, progress)
                swappedProgress = true
            } catch (error: Exception) {
                if (swappedArchive) {
                    if (hadArchive) moveOnto(archiveKeep, archive) else archive.delete()
                    sidecars.zip(sidecarKeeps).forEach { (live, kept) ->
                        if (kept.exists()) kept.copyTo(live, overwrite = true)
                    }
                }
                if (swappedProgress) {
                    if (hadProgress) moveOnto(progressKeep, progress) else progress.delete()
                }
                throw error
            } finally {
                archiveKeep.delete()
                progressKeep.delete()
                sidecarKeeps.forEach { it.delete() }
                incomingArchive.delete()
                incomingProgress.delete()
            }
        }

        private fun moveOnto(src: File, dest: File) {
            if (dest.exists() && !dest.delete()) error("BACKUP_KEEP")
            if (!src.renameTo(dest)) {
                src.copyTo(dest, overwrite = true)
                if (!src.delete() && src.exists()) error("BACKUP_KEEP")
            }
        }

        private fun ensureSchema(db: SQLiteDatabase) {
            db.execSQL("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            var version = 0
            db.rawQuery("SELECT value FROM meta WHERE key='schema_version'", null).use { cursor ->
                if (cursor.moveToFirst()) version = cursor.getString(0)?.toIntOrNull() ?: 0
            }
            if (version < 1) {
                db.execSQL(
                    """CREATE TABLE IF NOT EXISTS messages (
                        app_id TEXT NOT NULL, account_id TEXT NOT NULL, role_id TEXT NOT NULL, role_name TEXT NOT NULL,
                        message_id TEXT NOT NULL, sender TEXT NOT NULL, sent_at TEXT NOT NULL, text TEXT NOT NULL,
                        fingerprint TEXT NOT NULL, image_status TEXT NOT NULL, image_sha TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (app_id, account_id, role_id, message_id))""",
                )
                db.execSQL(
                    """CREATE TABLE IF NOT EXISTS revisions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, account_id TEXT NOT NULL,
                        role_id TEXT NOT NULL, message_id TEXT NOT NULL, old_fingerprint TEXT NOT NULL, new_fingerprint TEXT NOT NULL)""",
                )
                db.execSQL("CREATE TABLE IF NOT EXISTS media (sha TEXT PRIMARY KEY, bytes BLOB NOT NULL)")
                db.execSQL(
                    """CREATE TABLE IF NOT EXISTS sync_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, account_id TEXT NOT NULL,
                        role_id TEXT NOT NULL, mode TEXT NOT NULL, new_count INTEGER NOT NULL, updated_count INTEGER NOT NULL,
                        duplicate_count INTEGER NOT NULL,
                        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')))""",
                )
                db.execSQL("INSERT INTO meta(key, value) VALUES('schema_version', '1') ON CONFLICT(key) DO UPDATE SET value='1'")
                version = 1
            }
            if (version < 2) {
                val columns = mutableSetOf<String>()
                db.rawQuery("PRAGMA table_info(sync_log)", null).use { cursor ->
                    while (cursor.moveToNext()) columns.add(cursor.getString(1))
                }
                if ("product_version" !in columns) {
                    db.execSQL("ALTER TABLE sync_log ADD COLUMN product_version TEXT NOT NULL DEFAULT ''")
                }
                db.execSQL("UPDATE meta SET value='2' WHERE key='schema_version'")
                version = 2
            }
            if (version < 3) {
                db.execSQL("CREATE INDEX IF NOT EXISTS messages_lane_sent ON messages (app_id, account_id, role_id, sent_at, message_id)")
                db.execSQL("CREATE INDEX IF NOT EXISTS revisions_lane_message ON revisions (app_id, account_id, role_id, message_id)")
                db.execSQL("UPDATE meta SET value='3' WHERE key='schema_version'")
            }
            db.execSQL(
                """CREATE TABLE IF NOT EXISTS sync_receipts (
                    receipt_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')))""",
            )
        }

        private fun randomBytes(size: Int): ByteArray = ByteArray(size).also { SecureRandom().nextBytes(it) }

        private fun hex(bytes: ByteArray) = bytes.joinToString("") { "%02x".format(it) }

        private fun sha256(bytes: ByteArray): String {
            return hex(MessageDigest.getInstance("SHA-256").digest(bytes))
        }

        private fun hexToBytes(text: String): ByteArray? {
            if (text.isEmpty() || text.length % 2 != 0) return null
            if (text.any { it !in '0'..'9' && it !in 'a'..'f' && it !in 'A'..'F' }) return null
            return ByteArray(text.length / 2) { index ->
                text.substring(index * 2, index * 2 + 2).toInt(16).toByte()
            }
        }
    }
}
