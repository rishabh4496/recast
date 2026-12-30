package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SessionCookieTest {
    @Test
    fun sessionCookieMustContainTheCurrentToken() {
        assertTrue(SessionCookie.matches("other=1; __Host-recast=current", "current"))
        assertFalse(SessionCookie.matches("__Host-recast=old", "current"))
        assertFalse(SessionCookie.matches("__Host-recast-extra=current", "current"))
        assertEquals("__Host-recast=current; Path=/; Secure; HttpOnly; SameSite=Strict", SessionCookie.value("current"))
    }
}
