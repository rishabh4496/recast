package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.util.Base64

class PinningTest {
    private val validFp = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    private val otherFp = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"

    @Test
    fun parsePairingLink_valid() {
        val raw = "https://192.168.1.5:8601/pair#code=abcd2345&fp=${validFp.uppercase()}"
        val info = Pinning.parsePairingLink(raw)
        assertNotNull(info)
        assertEquals(Origin("192.168.1.5", 8601), info!!.origin)
        assertEquals("ABCD2345", info.code)
        assertEquals(validFp, info.fingerprintHex)
    }

    @Test
    fun parsePairingLink_withDefaultPortAndColonFp() {
        val colonFp = Pinning.formatFingerprintFull(validFp)
        val raw = "https://my-pc.local/pair#fp=$colonFp&code=ZYX98765"
        val info = Pinning.parsePairingLink(raw)
        assertNotNull(info)
        assertEquals(Origin("my-pc.local", 443), info!!.origin)
        assertEquals("ZYX98765", info.code)
        assertEquals(validFp, info.fingerprintHex)
    }

    @Test
    fun parsePairingLink_rejectsBadInputs() {
        assertNull(Pinning.parsePairingLink(null))
        assertNull(Pinning.parsePairingLink(""))
        assertNull(Pinning.parsePairingLink("http://192.168.1.5:8601/pair#code=ABCD2345&fp=$validFp"))
        assertNull(Pinning.parsePairingLink("https://user:pass@192.168.1.5:8601/pair#code=ABCD2345&fp=$validFp"))
        assertNull(Pinning.parsePairingLink("https://192.168.1.5:8601/other#code=ABCD2345&fp=$validFp"))
        assertNull(Pinning.parsePairingLink("https://192.168.1.5:8601/pair#code=AB&fp=$validFp"))
        assertNull(Pinning.parsePairingLink("https://192.168.1.5:8601/pair#code=ABCD2345&fp=1234"))
        assertNull(Pinning.parsePairingLink("https://192.168.1.5:8601/pair?code=ABCD2345&fp=$validFp"))
    }

    @Test
    fun parseOrigin_acceptsValidAddresses() {
        assertEquals(Origin("192.168.1.5", 8601), Pinning.parseOrigin("192.168.1.5:8601"))
        assertEquals(Origin("192.168.1.5", 8601), Pinning.parseOrigin("192.168.1.5"))
        assertEquals(Origin("192.168.1.5", 9443), Pinning.parseOrigin("https://192.168.1.5:9443/"))
        assertEquals(Origin("my-pc.local", 8601), Pinning.parseOrigin("  MY-PC.LOCAL:8601  "))
        assertEquals("https://[::1]:8601", Pinning.parseOrigin("[::1]:8601")?.baseUrl)
    }

    @Test
    fun parseOrigin_rejectsUnsafeOrInvalidAddresses() {
        assertNull(Pinning.parseOrigin(""))
        assertNull(Pinning.parseOrigin("http://192.168.1.5:8601"))
        assertNull(Pinning.parseOrigin("ftp://192.168.1.5:8601"))
        assertNull(Pinning.parseOrigin("https://evil@192.168.1.5:8601"))
        assertNull(Pinning.parseOrigin("https://192.168.1.5:8601/api/jobs"))
        assertNull(Pinning.parseOrigin("https://192.168.1.5:8601?x=1"))
        assertNull(Pinning.parseOrigin("https://192.168.1.5:8601#frag"))
        assertNull(Pinning.parseOrigin("https://192.168.1.5:70000"))
        assertNull(Pinning.parseOrigin("https://192.168.1.5:0"))
    }

    @Test
    fun originChecks_strictlyEnforceSchemeHostAndPort() {
        val origin = Origin("192.168.1.5", 8601)
        assertTrue(Pinning.isSameOrigin("https://192.168.1.5:8601/", origin))
        assertTrue(Pinning.isSameOrigin("https://192.168.1.5:8601/api/results/a.mp4", origin))
        assertFalse(Pinning.isSameOrigin("http://192.168.1.5:8601/", origin))
        assertFalse(Pinning.isSameOrigin("wss://192.168.1.5:8601/api/events", origin))
        assertTrue(Pinning.isSameSecureOrigin("wss://192.168.1.5:8601/api/events", origin))
        assertFalse(Pinning.isSameSecureOrigin("ws://192.168.1.5:8601/api/events", origin))
        assertFalse(Pinning.isSameOrigin("https://192.168.1.5:8602/", origin))
        assertFalse(Pinning.isSameOrigin("https://192.168.1.5.evil.com:8601/", origin))
        assertFalse(Pinning.isSameOrigin("https://user@192.168.1.5:8601/", origin))
        assertFalse(Pinning.isSameOrigin("javascript:alert(1)", origin))
    }

    @Test
    fun addressUpdateRequiresTheSamePairedDevice() {
        val config = ConnectionConfig(
            origin = Origin("192.168.1.5", 8601),
            fingerprintHex = validFp,
            token = "token",
            deviceId = "device-1",
            deviceName = "Phone"
        )

        assertTrue(MeResult(false, "device-1", "Phone", "Computer").belongsTo(config))
        assertFalse(MeResult(false, null, null, "Computer").belongsTo(config))
        assertFalse(MeResult(false, "device-2", "Other phone", "Computer").belongsTo(config))
        assertFalse(MeResult(true, null, null, "Computer").belongsTo(config))
    }

    @Test
    fun resolveSameOriginUrl_handlesRelativeAndBlocksExternal() {
        val origin = Origin("192.168.1.5", 8601)
        assertEquals(
            "https://192.168.1.5:8601/api/results/clip.mp4",
            Pinning.resolveSameOriginUrl("/api/results/clip.mp4", origin)
        )
        assertEquals(
            "https://192.168.1.5:8601/api/results/clip.mp4",
            Pinning.resolveSameOriginUrl("https://192.168.1.5:8601/api/results/clip.mp4", origin)
        )
        assertNull(Pinning.resolveSameOriginUrl("https://evil.example/a.mp4", origin))
        assertNull(Pinning.resolveSameOriginUrl("//evil.example/a.mp4", origin))
        assertNull(Pinning.resolveSameOriginUrl("http://192.168.1.5:8601/a.mp4", origin))
    }

    @Test
    fun fingerprintNormalizationFormattingAndPinCheck() {
        val formatted = Pinning.formatFingerprintFull(validFp)
        assertEquals(validFp, Pinning.normalizeHexFingerprint(formatted))
        assertEquals("01:23:45:67 \u2026 89:AB:CD:EF", Pinning.formatFingerprintShort(validFp))
        assertTrue(Pinning.verifyPinHex(formatted, validFp))
        assertFalse(Pinning.verifyPinHex(otherFp, validFp))
        assertFalse(Pinning.verifyPinHex("not-a-fp", validFp))
        assertFalse(Pinning.verifyPin(null, validFp))
    }

    @Test
    fun verifyPin_checksRealX509CertificateDerSha256() {
        // Throwaway expired self-signed test cert (CN=recast-unit-test, no private key).
        val derBase64 =
            "MIICrzCCAZegAwIBAgIBATANBgkqhkiG9w0BAQsFADAbMRkwFwYDVQQDDBByZWNhc3QtdW5pdC10ZXN0MB4XDTI1MDEwMTAwMDAwMFoXDTI1MDEwMjAwMDAwMFowGzEZMBcGA1UEAwwQcmVjYXN0LXVuaXQtdGVzdDCCASIwDQYJKoZIhvcNAQEBBQADggEPADCCAQoCggEBAJ0nNLqUBAZCac6RXCpRoXm2HiUSay2QOOmVZa9q4y1inbYto9A1dLQM6LrVd/PDaNapm/HNQ8Vvw/ojTnj9NyMqrZ6MhJoTPntUM83lCJG5rNDrs7CBWTmQsZdLSwrK3cPYQwx50sOUGHE/lfHiX8nz0jqDIZdClJJxG1GRqDDSe5SKLyWOegiUAsppk+l4qclfycAMdD5uwjL4mbLtA08Yb+8CAdiDh6Ev/vcZhy3ctnWCS/3mmVTXRlDkzkkmZCYFd6Za+e+kbBKuE4vvquX6lRDp8RkvxWBpobgUaRg+ZSQLx6JbhrBuavqeW8lVUY/WIc2g3LVe7Jiq/tzPm68CAwEAATANBgkqhkiG9w0BAQsFAAOCAQEAMBW4D3VJxTs9DY5AXMk5U4P9/dPD7G+5dDhzbDWH+jL7xIo4dIbEy2e3nELA7NiuQI/De74dHKqdolZ6ZkvmetlNCzE/g4sZISdeXydWHtgWI4MU0H0sQ6p90hr7DjD8FoXmm10fx16vrlgayKQXQi+i0w5i9bnLAfI/8I/esnLn1O4KhaKJJcE6EfSfk142W5e6j6AkN1wa9XHKHWEpMSvIs3epalJQ2mxOobPeRcK+j1jQmALcUsC6k0zMjwWrSUF9OGJR0jB6RPyjQZ5C7KdCxvELd3krulY+4Sr+psjd+eEK2snyMdPl+Lg8i1GtGFcev8aR3v2iZJmWwEYN+A=="
        val expectedFp = "3d0fedb97eacf9a2be86c6573a33c8f6c508212301cdb7b4a09be71d78355edd"
        val der = Base64.getDecoder().decode(derBase64)
        val cert = CertificateFactory.getInstance("X.509")
            .generateCertificate(ByteArrayInputStream(der)) as X509Certificate

        assertEquals(expectedFp, Pinning.certificateFingerprintHex(cert))
        assertTrue(Pinning.verifyPin(cert, expectedFp))
        assertTrue(Pinning.verifyPin(cert, Pinning.formatFingerprintFull(expectedFp)))
        assertFalse(Pinning.verifyPin(cert, otherFp))
        assertFalse(Pinning.verifyPin(cert, "not-a-pin"))
    }

    @Test
    fun sanitizeFileName_removesTraversalAndUnsafeChars() {
        assertEquals("clip.mp4", Pinning.sanitizeFileName("../../evil/clip.mp4"))
        assertEquals("a_b_c.png", Pinning.sanitizeFileName("a:b*?c.png"))
        assertEquals("recast-file", Pinning.sanitizeFileName("   ...  "))
        assertEquals("ABCD2345", Pinning.normalizeCode(" abcd-2345 "))
        assertNull(Pinning.normalizeCode("a"))
        assertNull(Pinning.normalizeCode("ABCD234"))
        assertNull(Pinning.normalizeCode("ABCD23456"))
        assertNull(Pinning.normalizeCode("ABCDI345"))
        assertNull(Pinning.normalizeCode("ABCD1234"))
    }
}
