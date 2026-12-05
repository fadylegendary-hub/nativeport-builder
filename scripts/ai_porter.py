import os
import sys
import glob
import shutil
import argparse
import subprocess
import urllib.request
import json

def run_cmd(cmd, cwd=None):
    print(f"\n[CMD] {cmd}")
    res = subprocess.run(cmd, shell=True, cwd=cwd, text=True, capture_output=True)
    if res.stdout:
        print(res.stdout[-2500:])
    if res.stderr:
        print(res.stderr[-2500:], file=sys.stderr)
    return res.returncode, res.stdout, res.stderr

def ask_gemini(prompt):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[WARN] GEMINI_API_KEY not set, skipping AI auto-patch.")
        return ""
    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key
    }
    req = urllib.request.Request(url, data=payload, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as e:
        print(f"[AI ERROR] {e}")
        return ""

def create_android_wrapper(app_dir, game_name, package_name):
    pkg_path = package_name.replace(".", "/")
    java_dir = os.path.join(app_dir, "app", "src", "main", "java", pkg_path)
    res_values = os.path.join(app_dir, "app", "src", "main", "res", "values")
    os.makedirs(java_dir, exist_ok=True)
    os.makedirs(res_values, exist_ok=True)

    with open(os.path.join(app_dir, "settings.gradle"), "w") as f:
        f.write('rootProject.name = "NativePortGame"\ninclude ":app"\n')

    with open(os.path.join(app_dir, "build.gradle"), "w") as f:
        f.write('''buildscript {
    repositories { google(); mavenCentral() }
    dependencies { classpath "com.android.tools.build:gradle:8.2.2" }
}
allprojects { repositories { google(); mavenCentral() } }
''')

    with open(os.path.join(app_dir, "app", "build.gradle"), "w") as f:
        f.write(f'''plugins {{ id "com.android.application" }}
android {{
    namespace "{package_name}"
    compileSdk 34
    defaultConfig {{
        applicationId "{package_name}"
        minSdk 24
        targetSdk 34
        versionCode 1
        versionName "1.0"
        ndk {{ abiFilters "arm64-v8a" }}
    }}
    buildTypes {{
        release {{ minifyEnabled false }}
    }}
    sourceSets {{
        main {{ jniLibs.srcDirs = ["src/main/jniLibs"] }}
    }}
}}
''')

    with open(os.path.join(res_values, "strings.xml"), "w") as f:
        f.write(f'<resources><string name="app_name">{game_name}</string></resources>\n')

    with open(os.path.join(app_dir, "app", "src", "main", "AndroidManifest.xml"), "w") as f:
        f.write(f'''<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <uses-feature android:glEsVersion="0x00020000" android:required="true" />
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.READ_EXTERNAL_STORAGE" />
    <uses-permission android:name="android.permission.WRITE_EXTERNAL_STORAGE" />
    <application android:label="@string/app_name" android:theme="@android:style/Theme.NoTitleBar.Fullscreen">
        <activity android:name=".MainActivity"
            android:exported="true"
            android:screenOrientation="landscape"
            android:configChanges="keyboard|keyboardHidden|orientation|screenSize|navigation">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
''')

    with open(os.path.join(java_dir, "MainActivity.java"), "w") as f:
        f.write(f'''package {package_name};
import android.app.NativeActivity;
import android.os.Bundle;
import android.view.View;

public class MainActivity extends NativeActivity {{
    static {{
        try {{ System.loadLibrary("SDL2"); }} catch (UnsatisfiedLinkError e) {{}}
        try {{ System.loadLibrary("openal"); }} catch (UnsatisfiedLinkError e) {{}}
        try {{ System.loadLibrary("main"); }} catch (UnsatisfiedLinkError e) {{}}
    }}
    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        getWindow().getDecorView().setSystemUiVisibility(
            View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY |
            View.SYSTEM_UI_FLAG_FULLSCREEN |
            View.SYSTEM_UI_FLAG_HIDE_NAVIGATION);
    }}
}}
''')

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-type", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--graphics", default="Auto-Detect")
    parser.add_argument("--touch", default="FPS Shooter")
    parser.add_argument("--gyro", default="true")
    args = parser.parse_args()

    os.makedirs("workspace", exist_ok=True)
    os.makedirs("output", exist_ok=True)
    src_dir = os.path.abspath("workspace/game_src")

    if args.source_type == "url":
        run_cmd(f"git clone --depth 1 --recursive {args.source} {src_dir}")
    else:
        run_cmd(f"unzip -q {args.source} -d {src_dir}")

    ndk_path = os.environ["NDK_PATH"]
    toolchain = os.path.join(ndk_path, "build/cmake/android.toolchain.cmake")
    deps_prefix = os.path.abspath("android-deps")
    build_dir = os.path.abspath("workspace/build-arm64")

    # Self-healing CMake build loop (up to 3 attempts)
    for attempt in range(1, 4):
        print(f"\n=== Native Build Attempt {attempt}/3 ===")
        cmake_cmd = (
            f"cmake -S {src_dir} -B {build_dir} -G Ninja "
            f"-DCMAKE_TOOLCHAIN_FILE={toolchain} "
            f"-DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-24 "
            f"-DCMAKE_POLICY_VERSION_MINIMUM=3.5 "
            f"-DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=BOTH "
            f"-DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=BOTH "
            f"-DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=BOTH "
            f"-DSDL2_DIR={deps_prefix}/lib/cmake/SDL2 "
            f"-DOpenAL_DIR={deps_prefix}/lib/cmake/OpenAL "
            f"-DCMAKE_BUILD_TYPE=Release"
        )
        rc, _, err = run_cmd(cmake_cmd)
        if rc == 0:
            rc, _, err = run_cmd(f"cmake --build {build_dir} -j$(nproc)")
        if rc == 0:
            print("[SUCCESS] Native ARM64 compilation succeeded!")
            break

        cmake_file = os.path.join(src_dir, "CMakeLists.txt")
        if os.path.exists(cmake_file) and attempt < 3:
            with open(cmake_file, "r", errors="ignore") as f:
                cmake_txt = f.read()[:6000]
            fix_prompt = (
                f"You are an Android NDK CMake expert. Fix this CMakeLists.txt so it compiles on Android arm64-v8a "
                f"without desktop-only errors. Return ONLY the full valid CMakeLists.txt content inside ```cmake ... ```.\n\n"
                f"ERROR LOG:\n{err[-2000:]}\n\nCURRENT CMakeLists.txt:\n{cmake_txt}"
            )
            ai_reply = ask_gemini(fix_prompt)
            if "```cmake" in ai_reply:
                new_cmake = ai_reply.split("```cmake")[1].split("```")[0].strip()
                with open(cmake_file, "w") as f:
                    f.write(new_cmake)
                shutil.rmtree(build_dir, ignore_errors=True)
                print("[AI] Applied AI-generated CMakeLists.txt patch, retrying...")
            else:
                break
        else:
            break

    # Package into Android APK
    app_dir = os.path.abspath("workspace/android_app")
    create_android_wrapper(app_dir, args.name, args.package)

    jni_dir = os.path.join(app_dir, "app/src/main/jniLibs/arm64-v8a")
    os.makedirs(jni_dir, exist_ok=True)
    for so_file in glob.glob(f"{deps_prefix}/lib/*.so") + glob.glob(f"{build_dir}/**/*.so", recursive=True):
        shutil.copy(so_file, jni_dir)

    # Generate Gradle wrapper & build APK
    run_cmd("gradle wrapper --gradle-version 8.5", cwd=app_dir)
    run_cmd("./gradlew assembleRelease", cwd=app_dir)

    unsigned_apk = os.path.join(app_dir, "app/build/outputs/apk/release/app-release-unsigned.apk")
    signed_apk = os.path.abspath(f"output/{args.package}-release.apk")
    keystore = os.path.abspath("workspace/debug.keystore")

    run_cmd(f'keytool -genkey -v -keystore {keystore} -storepass android -alias androiddebugkey -keypass android -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=NativePort,O=Android,C=US"')
    build_tools = sorted(glob.glob(os.path.join(os.environ["ANDROID_HOME"], "build-tools/*")))[-1]
    run_cmd(f"{build_tools}/zipalign -v -p 4 {unsigned_apk} workspace/aligned.apk")
    run_cmd(f"{build_tools}/apksigner sign --ks {keystore} --ks-pass pass:android --out {signed_apk} workspace/aligned.apk")
    print(f"\n[DONE] Signed APK ready at: {signed_apk}")

if __name__ == "__main__":
    main()
