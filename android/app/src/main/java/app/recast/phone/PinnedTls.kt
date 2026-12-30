package app.recast.phone

import java.net.InetSocketAddress
import java.security.SecureRandom
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSession
import javax.net.ssl.SSLSocket
import javax.net.ssl.SSLSocketFactory
import javax.net.ssl.X509TrustManager

data class PinnedTlsConfig(
    val sslSocketFactory: SSLSocketFactory,
    val hostnameVerifier: HostnameVerifier
)

object PinnedTls {
    private const val CONNECT_TIMEOUT_MS = 8_000

    /**
     * Builds a single-certificate pinned TLS configuration.
     * Only the certificate whose DER SHA-256 equals [expectedFingerprintHex] is accepted.
     * Hostname verification is replaced by checking the peer certificate against the pin,
     * because home-network IP addresses change.
     */
    fun create(expectedFingerprintHex: String): PinnedTlsConfig {
        val pin = Pinning.normalizeHexFingerprint(expectedFingerprintHex)
            ?: throw IllegalArgumentException("Invalid certificate fingerprint")

        val trustManager = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {
                throw CertificateException("Client certificates are not supported")
            }

            override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
                if (chain.isNullOrEmpty()) {
                    throw CertificateException("Server did not present a certificate")
                }
                if (!acceptsServerCertificate(chain, pin)) {
                    throw CertificateException("Certificate fingerprint mismatch")
                }
            }

            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
        }

        val sslContext = SSLContext.getInstance("TLS")
        sslContext.init(null, arrayOf(trustManager), SecureRandom())

        val hostnameVerifier = HostnameVerifier { _: String?, session: SSLSession? ->
            val cert = try {
                session?.peerCertificates?.firstOrNull() as? X509Certificate
            } catch (_: Exception) {
                null
            }
            acceptsServerCertificate(if (cert == null) null else arrayOf(cert), pin)
        }

        return PinnedTlsConfig(sslContext.socketFactory, hostnameVerifier)
    }

    fun applyTo(connection: HttpsURLConnection, config: PinnedTlsConfig) {
        connection.sslSocketFactory = config.sslSocketFactory
        connection.hostnameVerifier = config.hostnameVerifier
    }

    internal fun acceptsServerCertificate(
        chain: Array<out X509Certificate>?,
        expectedFingerprintHex: String
    ): Boolean {
        val expected = Pinning.normalizeHexFingerprint(expectedFingerprintHex) ?: return false
        val leaf = chain?.firstOrNull() ?: return false
        return Pinning.verifyPin(leaf, expected)
    }

    /**
     * Performs a bare TLS handshake solely to read the server's leaf certificate SHA-256
     * fingerprint during manual pairing. No HTTP request, header, cookie, or code is ever sent.
     */
    fun fetchServerCertificateFingerprint(origin: Origin, timeoutMs: Int = CONNECT_TIMEOUT_MS): String {
        var captured: X509Certificate? = null
        val inspector = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {
                throw CertificateException("Client certificates are not supported")
            }

            override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
                if (chain.isNullOrEmpty()) {
                    throw CertificateException("Server did not present a certificate")
                }
                captured = chain[0]
            }

            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
        }

        val context = SSLContext.getInstance("TLS")
        context.init(null, arrayOf(inspector), SecureRandom())

        val host = origin.host.trimStart('[').trimEnd(']')
        val socket = context.socketFactory.createSocket() as SSLSocket
        socket.use { tls ->
            tls.soTimeout = timeoutMs
            tls.connect(InetSocketAddress(host, origin.port), timeoutMs)
            tls.startHandshake()
            val leaf = captured ?: (tls.session.peerCertificates.firstOrNull() as? X509Certificate)
                ?: throw CertificateException("No certificate received")
            return Pinning.certificateFingerprintHex(leaf)
        }
    }
}
