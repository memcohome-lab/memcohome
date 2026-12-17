package org.memorysymbiosis.app

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import java.io.File

/** 记住已经导出过的消息编号。不保存聊天正文。 */
internal object ExportSeen {
    private const val NAME = "export-seen.sqlite"

    fun hasAny(context: Context, lanes: List<Triple<String, String, String>>): Boolean {
        if (lanes.isEmpty() || !File(context.filesDir, NAME).isFile) return false
        open(context).use { db ->
            val args = ArrayList<String>()
            val where = whereLanes(lanes, args)
            db.rawQuery("SELECT 1 FROM seen WHERE $where LIMIT 1", args.toTypedArray()).use { cursor ->
                return cursor.moveToFirst()
            }
        }
    }

    fun load(context: Context, lanes: List<Triple<String, String, String>>): HashSet<String> {
        val found = HashSet<String>()
        if (lanes.isEmpty() || !File(context.filesDir, NAME).isFile) return found
        open(context).use { db ->
            val args = ArrayList<String>()
            val where = whereLanes(lanes, args)
            db.rawQuery(
                "SELECT app_id, account_id, role_id, message_id FROM seen WHERE $where",
                args.toTypedArray(),
            ).use { cursor ->
                while (cursor.moveToNext()) {
                    found.add(cursor.getString(0) + "\n" + cursor.getString(1) + "\n" + cursor.getString(2) + "\n" + cursor.getString(3))
                }
            }
        }
        return found
    }

    fun add(context: Context, keys: Collection<String>) {
        if (keys.isEmpty()) return
        open(context).use { db ->
            db.beginTransaction()
            try {
                val statement = db.compileStatement("INSERT OR IGNORE INTO seen(app_id, account_id, role_id, message_id) VALUES(?,?,?,?)")
                for (key in keys) {
                    val parts = key.split("\n")
                    if (parts.size != 4 || parts.any { it.isEmpty() }) continue
                    statement.bindString(1, parts[0])
                    statement.bindString(2, parts[1])
                    statement.bindString(3, parts[2])
                    statement.bindString(4, parts[3])
                    statement.executeInsert()
                }
                statement.close()
                db.setTransactionSuccessful()
            } finally {
                db.endTransaction()
            }
        }
    }

    fun forget(context: Context, lanes: List<Triple<String, String, String>>) {
        if (lanes.isEmpty() || !File(context.filesDir, NAME).isFile) return
        open(context).use { db ->
            db.beginTransaction()
            try {
                val statement = db.compileStatement("DELETE FROM seen WHERE app_id=? AND account_id=? AND role_id=?")
                for (lane in lanes) {
                    if (lane.first.isEmpty() || lane.second.isEmpty() || lane.third.isEmpty()) continue
                    statement.bindString(1, lane.first)
                    statement.bindString(2, lane.second)
                    statement.bindString(3, lane.third)
                    statement.executeUpdateDelete()
                }
                statement.close()
                db.setTransactionSuccessful()
            } finally {
                db.endTransaction()
            }
        }
    }

    private fun whereLanes(lanes: List<Triple<String, String, String>>, args: ArrayList<String>): String {
        return lanes.joinToString(" OR ") {
            args.add(it.first)
            args.add(it.second)
            args.add(it.third)
            "(app_id=? AND account_id=? AND role_id=?)"
        }
    }

    private fun open(context: Context): SQLiteDatabase {
        val db = SQLiteDatabase.openOrCreateDatabase(File(context.filesDir, NAME), null)
        db.execSQL(
            """CREATE TABLE IF NOT EXISTS seen (
                app_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                role_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                PRIMARY KEY (app_id, account_id, role_id, message_id)
            )""",
        )
        return db
    }
}
