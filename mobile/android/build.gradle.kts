allprojects {
    repositories {
        google()
        mavenCentral()
    }
}

// Stripe's optional Issuing API is compile-only. These apps only accept payments.
project(":stripe_android").configurations.matching { it.name == "compileOnly" }.configureEach {
    dependencies.withType<ExternalModuleDependency>().configureEach {
        if (group == "com.stripe" && name == "stripe-android-issuing-push-provisioning") {
            exclude(group = "com.google.android.gms", module = "play-services-tapandpay")
        }
    }
}

val newBuildDir: Directory =
    rootProject.layout.buildDirectory
        .dir("../../build")
        .get()
rootProject.layout.buildDirectory.value(newBuildDir)

subprojects {
    val newSubprojectBuildDir: Directory = newBuildDir.dir(project.name)
    project.layout.buildDirectory.value(newSubprojectBuildDir)
}
subprojects {
    project.evaluationDependsOn(":app")
}

tasks.register<Delete>("clean") {
    delete(rootProject.layout.buildDirectory)
}
