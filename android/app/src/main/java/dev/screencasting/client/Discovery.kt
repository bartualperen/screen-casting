package dev.screencasting.client

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.util.Log
import java.util.concurrent.ConcurrentHashMap

/** Finds computers running Screen Casting on the local network (mDNS / DNS-SD). */
class Discovery(context: Context, private val onChange: () -> Unit) {
    data class Found(val service: String, val host: String, val port: Int, val fpPrefix: String, val hostName: String)

    private val nsd = context.getSystemService(Context.NSD_SERVICE) as NsdManager
    private val found = ConcurrentHashMap<String, Found>()
    private val pending = ArrayDeque<NsdServiceInfo>()
    private var resolving = false
    private var listener: NsdManager.DiscoveryListener? = null

    fun current(): List<Found> = found.values.sortedBy { it.service }

    fun start() {
        val l = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(serviceType: String) {}
            override fun onDiscoveryStopped(serviceType: String) {}
            override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                Log.w("ScreenCasting", "mDNS discovery failed: $errorCode")
            }
            override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) {}
            override fun onServiceFound(info: NsdServiceInfo) = enqueue(info)
            override fun onServiceLost(info: NsdServiceInfo) {
                if (found.remove(info.serviceName) != null) onChange()
            }
        }
        listener = l
        try {
            nsd.discoverServices("_screencasting._tcp", NsdManager.PROTOCOL_DNS_SD, l)
        } catch (e: Exception) {
            Log.w("ScreenCasting", "mDNS unavailable", e)
        }
    }

    fun stop() {
        listener?.let { try { nsd.stopServiceDiscovery(it) } catch (_: Exception) {} }
        listener = null
    }

    @Synchronized
    private fun enqueue(info: NsdServiceInfo) {
        pending.addLast(info)
        if (!resolving) next()
    }

    // NsdManager resolves one service at a time
    @Synchronized
    private fun next() {
        val info = pending.removeFirstOrNull()
        resolving = info != null
        if (info == null) return
        @Suppress("DEPRECATION")
        nsd.resolveService(info, object : NsdManager.ResolveListener {
            override fun onResolveFailed(si: NsdServiceInfo, errorCode: Int) = next()
            override fun onServiceResolved(si: NsdServiceInfo) {
                // prefer IPv4: link-local IPv6 needs a scope and is often filtered
                val all = if (android.os.Build.VERSION.SDK_INT >= 34) si.hostAddresses
                else @Suppress("DEPRECATION") listOfNotNull(si.host)
                val addr = (all.firstOrNull { it is java.net.Inet4Address } ?: all.firstOrNull())?.hostAddress
                if (addr != null) {
                    val attrs = si.attributes
                    found[si.serviceName] = Found(
                        si.serviceName, addr, si.port,
                        attrs["fp"]?.let { String(it) } ?: "",
                        attrs["host"]?.let { String(it) } ?: si.serviceName)
                    onChange()
                }
                next()
            }
        })
    }
}
