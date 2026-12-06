package dev.screencasting.client

import android.content.Context
import org.json.JSONObject
import java.security.MessageDigest

/** Computers this device is paired with, keyed by their TLS certificate fingerprint. */
class Hosts(context: Context) {
    private val prefs = context.getSharedPreferences("hosts", Context.MODE_PRIVATE)

    data class Host(val fp: String, val token: String, val name: String, val port: Int, val lastAddr: String?)

    @Synchronized
    fun all(): List<Host> {
        val j = JSONObject(prefs.getString("hosts", "{}")!!)
        return j.keys().asSequence().map { fp ->
            val h = j.getJSONObject(fp)
            Host(fp, h.getString("token"), h.optString("name", "?"), h.optInt("port", 27184),
                h.optString("addr").ifBlank { null })
        }.toList()
    }

    fun byFp(fp: String?) = if (fp == null) null else all().firstOrNull { it.fp.equals(fp, ignoreCase = true) }

    /** The mDNS announcement carries the first 16 hex digits of the fingerprint. */
    fun byPrefix(prefix: String?) =
        if (prefix.isNullOrBlank()) null else all().firstOrNull { it.fp.startsWith(prefix, ignoreCase = true) }

    @Synchronized
    fun put(fp: String, token: String, name: String, port: Int, addr: String?) {
        val j = JSONObject(prefs.getString("hosts", "{}")!!)
        val old = j.optJSONObject(fp.lowercase())
        j.put(fp.lowercase(), JSONObject().put("token", token).put("name", name).put("port", port)
            .put("addr", addr ?: old?.optString("addr") ?: ""))
        prefs.edit().putString("hosts", j.toString()).apply()
    }

    /** Remembers where a paired computer answered on Wi-Fi, for when mDNS is quiet. */
    @Synchronized
    fun updateAddr(fp: String, addr: String) {
        val j = JSONObject(prefs.getString("hosts", "{}")!!)
        val h = j.optJSONObject(fp.lowercase()) ?: return
        if (h.optString("addr") == addr) return
        h.put("addr", addr)
        prefs.edit().putString("hosts", j.toString()).apply()
    }

    @Synchronized
    fun forgetAll() {
        prefs.edit().clear().apply()
    }

    /** Fingerprint of the computer last seen over USB (its token is sent on the next USB connect). */
    var lastUsbFp: String?
        get() = prefs.getString("usb_fp", null)
        set(v) { prefs.edit().putString("usb_fp", v).apply() }

    companion object {
        fun sha256Hex(b: ByteArray): String =
            MessageDigest.getInstance("SHA-256").digest(b).joinToString("") { "%02x".format(it) }

        /** Must match host/screencasting/protocol.py pairing_code(). */
        fun pairingCode(fp: String, deviceId: String, nonce: String): String {
            val h = MessageDigest.getInstance("SHA-256").digest("${fp.lowercase()}|$deviceId|$nonce".toByteArray())
            val n = ((h[0].toLong() and 0xff) shl 24) or ((h[1].toLong() and 0xff) shl 16) or
                ((h[2].toLong() and 0xff) shl 8) or (h[3].toLong() and 0xff)
            return "%06d".format(n % 1_000_000)
        }
    }
}
