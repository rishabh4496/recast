package app.recast.phone

internal object SessionCookie {
    private const val NAME = "__Host-recast"

    fun matches(cookieHeader: String?, token: String): Boolean =
        cookieHeader.orEmpty().split(';').any { cookie ->
            val part = cookie.trim()
            part.startsWith("$NAME=") && part.substringAfter('=') == token
        }

    fun value(token: String): String = "$NAME=$token; Path=/; Secure; HttpOnly; SameSite=Strict"
}
