plugins {
	id("com.android.application")
	id("org.jetbrains.kotlin.android")
}

// The broker details come from the repo's .env, the same file the backend and
// the web UI read, so they are never committed. They end up inside the APK,
// which is fine for an app installed on your own phone but means the APK
// should not be shared.
fun dotenv(): Map<String, String> {
	val file = rootProject.file("../.env")
	if (!file.exists()) return emptyMap()
	return file.readLines()
		.map { it.trim() }
		.filter { it.isNotEmpty() && !it.startsWith("#") && it.contains("=") }
		.associate { line ->
			val key = line.substringBefore("=").trim()
			val value = line.substringAfter("=").trim().removeSurrounding("\"").removeSurrounding("'")
			key to value
		}
}

fun javaString(value: String) = "\"" + value.replace("\\", "\\\\").replace("\"", "\\\"") + "\""

val env = dotenv()

android {
	namespace = "io.github.aaronf.traintracker"
	compileSdk = 35

	defaultConfig {
		applicationId = "io.github.aaronf.traintracker"
		minSdk = 26
		targetSdk = 35
		versionCode = 2
		versionName = "1.0"

		buildConfigField("String", "MQTT_HOST", javaString(env["MQTT_HOST"] ?: ""))
		buildConfigField("int", "MQTT_PORT", (env["MQTT_PORT"] ?: "1883").toInt().toString())
		buildConfigField("String", "MQTT_USERNAME", javaString(env["MQTT_USERNAME"] ?: ""))
		buildConfigField("String", "MQTT_PASSWORD", javaString(env["MQTT_PASSWORD"] ?: ""))
	}

	buildFeatures {
		buildConfig = true
	}

	compileOptions {
		sourceCompatibility = JavaVersion.VERSION_17
		targetCompatibility = JavaVersion.VERSION_17
	}

	kotlinOptions {
		jvmTarget = "17"
	}

	// segments.json is copied in at build time: web/segments.json stays the
	// single source of truth for the backend, the web UI and this app.
	sourceSets["main"].assets.srcDir(layout.buildDirectory.dir("generated/segments"))
}

val copySegments = tasks.register<Copy>("copySegments") {
	from(rootProject.file("../web/segments.json"))
	into(layout.buildDirectory.dir("generated/segments"))
}

tasks.named("preBuild") {
	dependsOn(copySegments)
}

dependencies {
	implementation("org.eclipse.paho:org.eclipse.paho.client.mqttv3:1.2.5")

	testImplementation("junit:junit:4.13.2")
	// The JVM unit tests have no Android framework, so they bring their own org.json.
	testImplementation("org.json:json:20240303")
}
