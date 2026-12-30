package app.recast.phone

import android.content.ClipData
import android.content.Intent
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayInputStream
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

@RunWith(AndroidJUnit4::class)
class NativeSecurityInstrumentationTest {
    @Test
    fun pinnedTlsAcceptsTheExpectedLeafAndRejectsAnotherPin() {
        val certificate = testCertificate()
        val expected = Pinning.certificateFingerprintHex(certificate)
        val other = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"

        assertTrue(PinnedTls.acceptsServerCertificate(arrayOf(certificate), expected))
        assertFalse(PinnedTls.acceptsServerCertificate(arrayOf(certificate), other))
        assertFalse(PinnedTls.acceptsServerCertificate(emptyArray(), expected))
    }

    @Test
    fun bridgeOriginGuardRejectsAWebViewPageFromAnotherHost() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        val origin = Origin("pc.local", 8601)
        var view: WebView? = null
        val pageFinished = AtomicReference(CountDownLatch(1))
        instrumentation.runOnMainSync {
            view = WebView(context).apply {
                webViewClient = object : WebViewClient() {
                    override fun onPageFinished(view: WebView, url: String?) {
                        pageFinished.get().countDown()
                    }
                }
                loadDataWithBaseURL("https://pc.local:8601/", "<html></html>", "text/html", "UTF-8", "https://pc.local:8601/")
            }
        }
        assertTrue(pageFinished.get().await(5, TimeUnit.SECONDS))
        val webView = requireNotNull(view)
        val config = ConnectionConfig(origin, "0".repeat(64), "token", "device", "Phone")
        val bridge = RecastJsBridge(
            context,
            webView,
            { config },
            {},
            {},
            {},
            {},
            {}
        )

        try {
            val trusted = AtomicBoolean(false)
            instrumentation.runOnMainSync { trusted.set(bridge.isCurrentPageTrusted()) }
            assertTrue(trusted.get())

            val secondLoad = CountDownLatch(1)
            pageFinished.set(secondLoad)
            instrumentation.runOnMainSync {
                webView.loadDataWithBaseURL("https://attacker.example/", "<html></html>", "text/html", "UTF-8", "https://attacker.example/")
            }
            assertTrue(secondLoad.await(5, TimeUnit.SECONDS))
            instrumentation.runOnMainSync { trusted.set(bridge.isCurrentPageTrusted()) }
            assertFalse(trusted.get())
        } finally {
            bridge.shutdown()
            instrumentation.runOnMainSync { webView.destroy() }
        }
    }

    @Test
    fun shareReceiverFiltersTheAppsOwnFileProviderAuthority() {
        val own = android.net.Uri.parse("content://app.recast.phone.fileprovider/cache/shared/private.jpg")
        val other = android.net.Uri.parse("content://photos.example/shared/photo.jpg")
        val intent = Intent(Intent.ACTION_SEND).putExtra(Intent.EXTRA_STREAM, own).apply {
            clipData = ClipData.newRawUri("shared", other).apply { addItem(ClipData.Item(own)) }
        }

        assertTrue(ShareUriFilter.extractSharedUris(intent, "APP.RECAST.PHONE.FILEPROVIDER") == listOf(other))
    }

    private fun testCertificate(): X509Certificate {
        val derBase64 =
            "MIICrzCCAZegAwIBAgIBATANBgkqhkiG9w0BAQsFADAbMRkwFwYDVQQDDBByZWNhc3QtdW5pdC10ZXN0MB4XDTI1MDEwMTAwMDAwMFoXDTI1MDEwMjAwMDAwMFowGzEZMBcGA1UEAwwQcmVjYXN0LXVuaXQtdGVzdDCCASIwDQYJKoZIhvcNAQEBBQADggEPADCCAQoCggEBAJ0nNLqUBAZCac6RXCpRoXm2HiUSay2QOOmVZa9q4y1inbYto9A1dLQM6LrVd/PDaNapm/HNQ8Vvw/ojTnj9NyMqrZ6MhJoTPntUM83lCJG5rNDrs7CBWTmQsZdLSwrK3cPYQwx50sOUGHE/lfHiX8nz0jqDIZdClJJxG1GRqDDSe5SKLyWOegiUAsppk+l4qclfycAMdD5uwjL4mbLtA08Yb+8CAdiDh6Ev/vcZhy3ctnWCS/3mmVTXRlDkzkkmZCYFd6Za+e+kbBKuE4vvquX6lRDp8RkvxWBpobgUaRg+ZSQLx6JbhrBuavqeW8lVUY/WIc2g3LVe7Jiq/tzPm68CAwEAATANBgkqhkiG9w0BAQsFAAOCAQEAMBW4D3VJxTs9DY5AXMk5U4P9/dPD7G+5dDhzbDWH+jL7xIo4dIbEy2e3nELA7NiuQI/De74dHKqdolZ6ZkvmetlNCzE/g4sZISdeXydWHtgWI4MU0H0sQ6p90hr7DjD8FoXmm10fx16vrlgayKQXQi+i0w5i9bnLAfI/8I/esnLn1O4KhaKJJcE6EfSfk142W5e6j6AkN1wa9XHKHWEpMSvIs3epalJQ2mxOobPeRcK+j1jQmALcUsC6k0zMjwWrSUF9OGJR0jB6RPyjQZ5C7KdCxvELd3krulY+4Sr+psjd+eEK2snyMdPl+Lg8i1GtGFcev8aR3v2iZJmWwEYN+A=="
        val der = android.util.Base64.decode(derBase64, android.util.Base64.DEFAULT)
        return CertificateFactory.getInstance("X.509")
            .generateCertificate(ByteArrayInputStream(der)) as X509Certificate
    }
}
