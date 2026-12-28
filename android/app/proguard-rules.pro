# Keep the JavaScript bridge interface exposed to the WebView.
-keepattributes JavascriptInterface
-keepclassmembers class app.recast.phone.RecastJsBridge {
    @android.webkit.JavascriptInterface <methods>;
}

# Keep ZXing barcode scanner classes referenced from layouts/reflection.
-keep class com.journeyapps.barcodescanner.** { *; }
-keep class com.google.zxing.** { *; }
-dontwarn com.google.zxing.**
