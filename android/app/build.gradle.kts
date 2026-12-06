import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Release signing: point the SCREEN_CASTING_KEYSTORE_PROPERTIES environment variable (or the
// Gradle property screenCastingKeystore) at a properties file with storeFile, storePassword,
// keyAlias and keyPassword. Without one, release builds fall back to the debug key.
val releaseSigning: Properties? =
    (System.getenv("SCREEN_CASTING_KEYSTORE_PROPERTIES") ?: findProperty("screenCastingKeystore") as String?)
        ?.let { file(it) }
        ?.takeIf { it.exists() }
        ?.let { f -> Properties().apply { f.inputStream().use { load(it) } } }

android {
    namespace = "dev.screencasting.client"
    compileSdk = 36

    defaultConfig {
        applicationId = "dev.screencasting.client"
        minSdk = 23
        targetSdk = 36
        versionCode = 2
        versionName = "0.1.1"
    }

    buildFeatures {
        buildConfig = true
    }

    signingConfigs {
        releaseSigning?.let { p ->
            create("release") {
                storeFile = file(p.getProperty("storeFile"))
                storePassword = p.getProperty("storePassword")
                keyAlias = p.getProperty("keyAlias")
                keyPassword = p.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"))
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}
