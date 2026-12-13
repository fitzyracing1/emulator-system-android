plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

android {
    namespace = "com.fitzyracing1.emulatorsystem"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.fitzyracing1.emulatorsystem"
        minSdk = 24
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0"
        ndk {
            abiFilters += listOf("arm64-v8a", "x86_64")
        }
    }

    buildTypes {
        debug { isMinifyEnabled = false }
        release { isMinifyEnabled = false }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        buildPython("/usr/bin/python3.13")
        pip {
            install("cryptography==42.0.8")
        }
    }
}
