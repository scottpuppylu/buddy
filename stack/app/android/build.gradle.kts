allprojects {
    repositories {
        google()
        mavenCentral()
    }
}

val newBuildDir: Directory =
    rootProject.layout.buildDirectory
        .dir("../../build")
        .get()
rootProject.layout.buildDirectory.value(newBuildDir)

subprojects {
    // flutter_tools passes -Pflutter.installedNdkVersions with what it finds in the SDK and would
    // run sdkmanager there. The NDK is given by XL_NDK, so tell the Flutter plugin it is present.
    extra["flutter.installedNdkVersions"] = "28.2.13676358"
}

subprojects {
    val newSubprojectBuildDir: Directory = newBuildDir.dir(project.name)
    project.layout.buildDirectory.value(newSubprojectBuildDir)
}
subprojects {
    // Plugins ask for the platform they were written against (audio_session: 35). The app compiles
    // against 36, so every plugin does too.
    afterEvaluate {
        extensions.findByType(com.android.build.api.dsl.LibraryExtension::class.java)?.compileSdk = 36
    }
}
subprojects {
    project.evaluationDependsOn(":app")
}

tasks.register<Delete>("clean") {
    delete(rootProject.layout.buildDirectory)
}
