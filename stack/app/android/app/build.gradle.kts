import java.util.Properties

plugins {
    id("com.android.application")
    id("com.google.devtools.ksp")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// The release key comes from the build process only (tool/build_release.ps1): nothing is stored in
// the repository, and a missing key stops a release build instead of falling back to a test key.
val keyStorePath = providers.environmentVariable("XL_KEYSTORE").orNull
val keyStorePass = providers.environmentVariable("XL_KEYSTORE_PASSWORD").orNull
val keyStoreAlias = providers.environmentVariable("XL_KEY_ALIAS").orNull ?: "buddy"
// A package for the emulator (tool/build_release.ps1 -Task emu): x86_64, and pairing also takes 127.0.0.1. Never delivered.
val emulator = providers.environmentVariable("XL_EMULATOR").orNull == "1"
// The name under the icon: XL_APP_NAME, else `name` in own.properties (the file may be missing).
val own = Properties().apply { file("own.properties").takeIf { it.isFile }?.reader()?.use { load(it) } }
val appName = providers.environmentVariable("XL_APP_NAME").orNull.orEmpty().trim().ifEmpty { own.getProperty("name", "夥伴").trim() }
val hasReleaseKey = !keyStorePath.isNullOrBlank() && !keyStorePass.isNullOrEmpty() && file(keyStorePath).isFile

android {
    namespace = "app.buddy.phone"
    compileSdk = flutter.compileSdkVersion
    // Only used to strip libflutter.so; there is no native code of our own.
    ndkVersion = "28.2.13676358"
    providers.environmentVariable("XL_NDK").orNull?.let { ndkPath = it }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        applicationId = "app.buddy.phone"
        minSdk = maxOf(26, flutter.minSdkVersion)
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
        buildConfigField("boolean", "EMULATOR", "$emulator")
        // In a resource a backslash, a quote and a leading @ or ? mean something else.
        resValue("string", "app_name", appName.replace(Regex("[\\\\'\"]|^[@?]")) { "\\" + it.value })
    }
    buildFeatures { buildConfig = true; resValues = true }

    signingConfigs {
        if (hasReleaseKey) {
            create("release") {
                storeFile = file(keyStorePath!!)
                storePassword = keyStorePass
                keyAlias = keyStoreAlias
                keyPassword = keyStorePass
            }
        }
    }

    buildTypes {
        release {
            signingConfig = signingConfigs.findByName("release")
            // strips the generic signatures nimbus-jose-jwt reads its JSON with, and that would only
            // show up on a phone. The size it saves is not worth a crash nobody here can see.
            isMinifyEnabled = false
            isShrinkResources = false
        }
    }

    // ML Kit brings every ABI; the app itself is arm64 only.
    packaging { jniLibs { excludes += setOf("lib/x86/**", if (emulator) "lib/arm64-v8a/**" else "lib/x86_64/**", "lib/armeabi-v7a/**") } }

    testOptions {
        unitTests {
            isIncludeAndroidResources = true
            all { test ->
                // Robolectric keeps its Android jars under user.home; XL_TEST_HOME moves them.
                System.getenv("XL_TEST_HOME")?.let { test.systemProperty("user.home", it) }
                System.getenv("XL_PAIR_FILE")?.let { test.systemProperty("xl.pair.file", it) }
                // 1 when that fake server is new enough to answer guard_ok.
                System.getenv("XL_GUARD")?.let { test.systemProperty("xl.guard", it) }
                test.maxHeapSize = "1g"
                test.jvmArgs("-XX:ActiveProcessorCount=8")
            }
        }
    }
}

gradle.taskGraph.whenReady {
    val release = allTasks.any { it.project == project && Regex("(package|assemble|bundle)Release").matches(it.name) }
    if (release && !hasReleaseKey) {
        throw GradleException("Release signing key missing: set XL_KEYSTORE and XL_KEYSTORE_PASSWORD (see tool/build_release.ps1).")
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

// Flutter copies its assets into the folder the unit tests package, without telling Gradle.
tasks.matching { it.name == "packageDebugUnitTestForUnitTest" }.configureEach { dependsOn("copyFlutterAssetsDebug") }

// The newest releases that still compile against SDK 36, the newest this AGP supports.
dependencies {
    implementation("androidx.core:core-ktx:1.18.0")
    implementation("androidx.room:room-ktx:2.8.5")
    ksp("androidx.room:room-compiler:2.8.5")
    implementation("androidx.work:work-runtime-ktx:2.12.0")
    implementation("com.google.crypto.tink:tink-android:1.24.0")
    implementation("com.nimbusds:nimbus-jose-jwt:10.11.1")
    implementation("com.squareup.okhttp3:okhttp:5.4.0")
    implementation("com.squareup.okhttp3:okhttp-coroutines:5.4.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.18.1")
    testImplementation("com.squareup.okhttp3:mockwebserver3:5.4.0")
}

flutter {
    source = "../.."
}
