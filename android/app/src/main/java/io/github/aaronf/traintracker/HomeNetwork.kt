package io.github.aaronf.traintracker

import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import java.io.IOException
import java.net.InetSocketAddress

/**
 * Finds the network the broker answers on. That is the whole test for "home":
 *
 * - Wi-Fi, when the phone is in the house.
 * - A VPN back to the house, over anyone's Wi-Fi or mobile data.
 *
 * A Wi-Fi or VPN the broker doesn't answer on is someone else's, and bare
 * mobile data is never tried: the broker's address means something else there.
 */
object HomeNetwork {
	private const val TIMEOUT_MS = 3_000

	/** Blocks for up to three seconds per network. Not for the main thread. */
	fun find(connectivity: ConnectivityManager): Network? = candidates(connectivity).firstOrNull(::brokerAnswers)

	// Wi-Fi comes first so that at home the board stays on the local network
	// even with a VPN to somewhere else switched on.
	@Suppress("DEPRECATION") // allNetworks: the replacement is a callback, and this is a one-off look
	private fun candidates(connectivity: ConnectivityManager): List<Network> {
		val wifi = mutableListOf<Network>()
		val vpn = mutableListOf<Network>()
		for (network in connectivity.allNetworks) {
			val capabilities = connectivity.getNetworkCapabilities(network) ?: continue
			when {
				// A VPN also reports the transport it runs over, so check it first.
				capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN) -> vpn += network
				capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> wifi += network
			}
		}
		return wifi + vpn
	}

	// The socket is tied to the one network, so the answer is about that network
	// and not whichever one Android would have picked.
	private fun brokerAnswers(network: Network): Boolean = try {
		network.socketFactory.createSocket().use {
			it.connect(InetSocketAddress(BuildConfig.MQTT_HOST, BuildConfig.MQTT_PORT), TIMEOUT_MS)
		}
		true
	} catch (e: IOException) {
		false
	} catch (e: SecurityException) {
		false
	}
}
