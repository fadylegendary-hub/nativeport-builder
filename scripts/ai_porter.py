#!/usr/bin/env python3
"""
NativePort AI — Autonomous Cloud Porting & Self-Healing Build Engine.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None

ROOT_DIR = Path.cwd()
WORKDIR = ROOT_DIR / "workdir"
GAME_SRC_DIR = WORKDIR / "game_src"
ANDROID_PROJ_DIR = WORKDIR / "android_project"
PREBUILT_DIR = ROOT_DIR / "prebuilt_libs"
SDL2_DIR = ROOT_DIR / "third_party" / "SDL2"
DIST_DIR = ROOT_DIR / "dist"


def log_stage(stage_num: int, title: str) -> None:
    print(f"\n{'=' * 72}", flush=True)
    print(f"[STAGE {stage_num}/5] {title}", flush=True)
    print(f"{'=' * 72}\n", flush=True)


def run_cmd(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    print(f"$ {' '.join(cmd)}", flush=True)
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    if proc.stdout:
        print(proc.stdout, flush=True)
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd, output=proc.stdout)
    return proc


def get_gemini_client():
    return os.environ.get("GEMINI_API_KEY", "").strip() or None

def call_gemini_json(api_key, prompt, fallback):
    if not api_key:
        return fallback
    for model_name in ("gemini-2.5-pro", "gemini-2.5-flash"):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        body = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "x-goog-api-key": api_key})
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                raw = json.loads(resp.read().decode())["candidates"][0]["content"]["parts"][0]["text"].strip()
                raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
                return json.loads(raw)
        except Exception as exc:
            print(f"[AI] {model_name} failed: {exc}", flush=True)
    return fallback
            raw = (response.text or "").strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```(?:json)?\s*", "", raw)
                raw = re.sub(r"\s*```$", "", raw)
            return json.loads(raw)
        except Exception as exc:
            print(f"[AI] Model {model_name} failed: {exc}", flush=True)
    return fallback


def acquire_source(source_type: str, source_path_or_url: str) -> Path:
    if WORKDIR.exists():
        shutil.rmtree(WORKDIR)
    GAME_SRC_DIR.mkdir(parents=True, exist_ok=True)

    if source_type == "zip":
        zip_path = ROOT_DIR / source_path_or_url
        if not zip_path.exists():
            raise FileNotFoundError(f"Uploaded archive not found: {zip_path}")
        print(f"Extracting {zip_path} -> {GAME_SRC_DIR}", flush=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(GAME_SRC_DIR)
    else:
        url = source_path_or_url.strip()
        if not url.startswith("http"):
            raise ValueError(f"Invalid GitHub repository URL: {url}")
        run_cmd(["git", "clone", "--depth", "1", "--recursive", url, str(GAME_SRC_DIR)])

    entries = [p for p in GAME_SRC_DIR.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return GAME_SRC_DIR


def scan_project_tree(src_root: Path) -> dict[str, Any]:
    cmake_files: list[str] = []
    makefiles: list[str] = []
    sln_files: list[str] = []
    c_cpp_files: list[str] = []
    header_dirs: set[str] = set()
    entry_points: list[str] = []

    for path in sorted(src_root.rglob("*")):
        if any(part.startswith(".") or part in {"build", "cmake-build-debug", "out"} for part in path.parts):
            continue
        rel = path.relative_to(src_root).as_posix()
        if path.name == "CMakeLists.txt":
            cmake_files.append(rel)
        elif path.name.lower() in {"makefile", "gnumakefile"}:
            makefiles.append(rel)
        elif path.suffix.lower() in {".sln", ".vcxproj"}:
            sln_files.append(rel)
        elif path.suffix.lower() in {".c", ".cc", ".cpp", ".cxx"}:
            c_cpp_files.append(rel)
            try:
                content = path.read_text(encoding="utf-8", errors="ignore")
                if re.search(r"\b(SDL_main|main|WinMain)\s*\(", content):
                    entry_points.append(rel)
            except OSError:
                pass
        elif path.suffix.lower() in {".h", ".hpp", ".hh"}:
            header_dirs.add(path.parent.relative_to(src_root).as_posix())

    return {
        "cmake_files": cmake_files,
        "makefiles": makefiles,
        "sln_files": sln_files,
        "c_cpp_files": c_cpp_files,
        "header_dirs": sorted(header_dirs),
        "entry_points": entry_points,
    }


def apply_desktop_compatibility_shims(src_root: Path, graphics_backend: str) -> None:
    shim_dir = src_root / "_nativeport_shims"
    shim_dir.mkdir(parents=True, exist_ok=True)
    windows_shim = shim_dir / "windows.h"
    windows_shim.write_text(
        """#ifndef NATIVEPORT_WINDOWS_SHIM_H
#define NATIVEPORT_WINDOWS_SHIM_H
#include <stdint.h>
#include <unistd.h>
typedef int BOOL;
typedef unsigned long DWORD;
typedef unsigned int UINT;
typedef void* HANDLE;
typedef void* HWND;
typedef void* HINSTANCE;
#ifndef TRUE
#define TRUE 1
#endif
#ifndef FALSE
#define FALSE 0
#endif
static inline void Sleep(DWORD ms) { usleep((useconds_t)ms * 1000); }
#endif
""",
        encoding="utf-8",
    )


def build_default_android_cmake(
    src_root: Path,
    scan: dict[str, Any],
    graphics_backend: str,
) -> str:
    rel_src_from_jni = os.path.relpath(src_root, ANDROID_PROJ_DIR / "app" / "src" / "main" / "cpp").replace("\\", "/")
    source_list = [f'"{rel_src_from_jni}/{f}"' for f in scan["c_cpp_files"][:250]]
    include_list = [f'"{rel_src_from_jni}"', f'"{rel_src_from_jni}/_nativeport_shims"'] + [
        f'"{rel_src_from_jni}/{d}"' for d in scan["header_dirs"] if d != "."
    ]

    gl_libs = "GL4ES GLESv2 EGL" if graphics_backend in {"auto", "gl4es"} else "vulkan"
    gl_defs = "-DUSE_GL4ES=1" if graphics_backend in {"auto", "gl4es"} else "-DUSE_VULKAN=1"

    sources_block = "\n    ".join(source_list)
    includes_block = "\n    ".join(include_list)

    return f"""cmake_minimum_required(VERSION 3.22.1)
project(nativeport_game C CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_C_STANDARD 11)
set(PREBUILT_ABI_DIR "${{CMAKE_CURRENT_LIST_DIR}}/../../../../../prebuilt_libs/${{ANDROID_ABI}}")

add_library(SDL2 SHARED IMPORTED)
set_target_properties(SDL2 PROPERTIES
    IMPORTED_LOCATION "${{PREBUILT_ABI_DIR}}/lib/libSDL2.so"
    INTERFACE_INCLUDE_DIRECTORIES "${{PREBUILT_ABI_DIR}}/include/SDL2"
)

add_library(OpenAL SHARED IMPORTED)
set_target_properties(OpenAL PROPERTIES
    IMPORTED_LOCATION "${{PREBUILT_ABI_DIR}}/lib/libopenal.so"
    INTERFACE_INCLUDE_DIRECTORIES "${{PREBUILT_ABI_DIR}}/include/AL"
)

add_library(GL4ES SHARED IMPORTED)
set_target_properties(GL4ES PROPERTIES
    IMPORTED_LOCATION "${{PREBUILT_ABI_DIR}}/lib/libGL.so"
    INTERFACE_INCLUDE_DIRECTORIES "${{PREBUILT_ABI_DIR}}/include"
)

add_library(main SHARED
    "${{CMAKE_CURRENT_LIST_DIR}}/nativeport_jni.cpp"
    {sources_block}
)

target_include_directories(main PRIVATE
    "${{PREBUILT_ABI_DIR}}/include"
    "${{PREBUILT_ABI_DIR}}/include/SDL2"
    "${{PREBUILT_ABI_DIR}}/include/AL"
    {includes_block}
)

target_compile_definitions(main PRIVATE
    __ANDROID__=1
    SDL_MAIN_HANDLED=0
    {gl_defs}
)

target_link_libraries(main
    SDL2
    OpenAL
    {gl_libs}
    android
    log
    z
    m
    dl
)
"""


def generate_ai_port_plan(
    client: Any,
    src_root: Path,
    scan: dict[str, Any],
    graphics_backend: str,
) -> dict[str, Any]:
    existing_cmake = ""
    if scan["cmake_files"]:
        first_cmake = src_root / scan["cmake_files"][0]
        existing_cmake = first_cmake.read_text(encoding="utf-8", errors="ignore")[:8000]

    default_cmake = build_default_android_cmake(src_root, scan, graphics_backend)
    fallback = {
        "analysis": "Rule-based C/C++ SDL2 + OpenAL + GL4ES Android NDK wrapper generated.",
        "patches": [],
        "cmake_content": default_cmake,
    }
    if client is None:
        return fallback

    prompt = f"""You are a Principal Android NDK & Game Porting Engineer.
Analyze this PC game source tree and produce an Android NDK CMakeLists.txt plus any immediate code patches needed so it compiles into a shared library `libmain.so` for Android `arm64-v8a`.

Project scan:
- Entry points: {json.dumps(scan['entry_points'][:10])}
- CMakeLists.txt files: {json.dumps(scan['cmake_files'][:10])}
- Makefiles: {json.dumps(scan['makefiles'][:5])}
- Header directories: {json.dumps(scan['header_dirs'][:40])}
- C/C++ files (up to 120): {json.dumps(scan['c_cpp_files'][:120])}
- Graphics backend requested: {graphics_backend}

Existing root CMakeLists.txt (if any):
```cmake
{existing_cmake}
```

Respond strictly as JSON with keys: "analysis", "patches" (array of {{"file","search","replace"}}), and "cmake_content".
"""
    return call_gemini_json(client, prompt, fallback)


def apply_patches(src_root: Path, patches: list[dict[str, str]]) -> int:
    applied = 0
    for patch in patches:
        rel_file = patch.get("file", "").lstrip("/")
        search = patch.get("search", "")
        replace = patch.get("replace", "")
        if not rel_file or not search:
            continue
        target = src_root / rel_file
        if not target.exists():
            continue
        content = target.read_text(encoding="utf-8", errors="ignore")
        if search in content:
            target.write_text(content.replace(search, replace, 1), encoding="utf-8")
            applied += 1
            print(f"[PATCH] Applied fix to {rel_file}", flush=True)
    return applied


def prepare_launcher_icon(icon_path: str, res_dir: Path, game_name: str) -> None:
    mipmap_dir = res_dir / "mipmap-xxxhdpi"
    mipmap_dir.mkdir(parents=True, exist_ok=True)
    out_icon = mipmap_dir / "ic_launcher.png"

    if icon_path:
        candidate = ROOT_DIR / icon_path
        if candidate.exists():
            if Image is not None:
                img = Image.open(candidate).convert("RGBA").resize((192, 192))
                img.save(out_icon, format="PNG")
            else:
                shutil.copy2(candidate, out_icon)
            return

    if Image is not None:
        img = Image.new("RGBA", (192, 192), (11, 18, 32, 255))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([24, 24, 168, 168], radius=36, outline=(16, 185, 129, 255), width=8)
        draw.ellipse([66, 66, 126, 126], fill=(6, 182, 212, 255))
        img.save(out_icon, format="PNG")
    else:
        out_icon.write_bytes(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
            b"\x00\x00\x00\rIDATx\x9cc`\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )


def generate_android_project(
    game_name: str,
    package_name: str,
    target_arch: str,
    touch_enabled: bool,
    touch_preset: str,
    enable_gyro: bool,
    icon_path: str,
    cmake_content: str,
) -> None:
    if ANDROID_PROJ_DIR.exists():
        shutil.rmtree(ANDROID_PROJ_DIR)

    app_dir = ANDROID_PROJ_DIR / "app"
    cpp_dir = app_dir / "src" / "main" / "cpp"
    java_pkg_dir = app_dir / "src" / "main" / "java" / Path(*package_name.split("."))
    sdl_java_dest = app_dir / "src" / "main" / "java" / "org" / "libsdl" / "app"
    res_dir = app_dir / "src" / "main" / "res"
    jni_libs_dir = app_dir / "src" / "main" / "jniLibs"

    for d in (cpp_dir, java_pkg_dir, sdl_java_dest, res_dir / "values", jni_libs_dir):
        d.mkdir(parents=True, exist_ok=True)

    sdl_java_src = SDL2_DIR / "android-project" / "app" / "src" / "main" / "java" / "org" / "libsdl" / "app"
    if sdl_java_src.exists():
        for java_file in sdl_java_src.glob("*.java"):
            shutil.copy2(java_file, sdl_java_dest / java_file.name)

    abis = ["arm64-v8a", "armeabi-v7a"] if target_arch == "universal" else ["arm64-v8a"]
    for abi in abis:
        abi_src = PREBUILT_DIR / abi / "lib"
        abi_dst = jni_libs_dir / abi
        abi_dst.mkdir(parents=True, exist_ok=True)
        for so_name in ("libSDL2.so", "libopenal.so", "libGL.so"):
            so_file = abi_src / so_name
            if so_file.exists():
                shutil.copy2(so_file, abi_dst / so_name)

    abi_filters = ", ".join(f'"{a}"' for a in abis)

    (ANDROID_PROJ_DIR / "settings.gradle").write_text(
        f'rootProject.name = "{game_name}"\ninclude ":app"\n',
        encoding="utf-8",
    )

    (ANDROID_PROJ_DIR / "build.gradle").write_text(
        """buildscript {
    repositories { google(); mavenCentral() }
    dependencies { classpath 'com.android.tools.build:gradle:8.3.2' }
}
allprojects { repositories { google(); mavenCentral() } }
""",
        encoding="utf-8",
    )

    (ANDROID_PROJ_DIR / "gradle.properties").write_text(
        "org.gradle.jvmargs=-Xmx4096m -Dfile.encoding=UTF-8\nandroid.useAndroidX=true\n",
        encoding="utf-8",
    )

    (app_dir / "build.gradle").write_text(
        f"""plugins {{ id 'com.android.application' }}
android {{
    namespace "{package_name}"
    compileSdk 34
    ndkVersion "{os.environ.get('ANDROID_NDK_VERSION', '26.3.11579264')}"
    defaultConfig {{
        applicationId "{package_name}"
        minSdk 24
        targetSdk 34
        versionCode 1
        versionName "1.0"
        ndk {{ abiFilters {abi_filters} }}
        externalNativeBuild {{ cmake {{ arguments "-DANDROID_STL=c++_shared" }} }}
    }}
    buildTypes {{ release {{ minifyEnabled false; signingConfig null }} }}
    externalNativeBuild {{ cmake {{ path "src/main/cpp/CMakeLists.txt"; version "3.22.1" }} }}
    packagingOptions {{ jniLibs {{ pickFirsts += ['**/*.so'] }} }}
}}
""",
        encoding="utf-8",
    )

    safe_label = game_name.replace('"', "").replace("<", "").replace(">", "")
    (res_dir / "values" / "strings.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?>\n<resources><string name="app_name">{safe_label}</string></resources>\n',
        encoding="utf-8",
    )

    prepare_launcher_icon(icon_path, res_dir, game_name)

    (app_dir / "src" / "main" / "AndroidManifest.xml").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <uses-feature android:glEsVersion="0x00020000" android:required="true" />
    <uses-feature android:name="android.hardware.touchscreen" android:required="false" />
    <application
        android:allowBackup="true"
        android:icon="@mipmap/ic_launcher"
        android:label="@string/app_name"
        android:hardwareAccelerated="true"
        android:theme="@android:style/Theme.NoTitleBar.Fullscreen">
        <activity
            android:name=".MainActivity"
            android:configChanges="layoutDirection|locale|orientation|uiMode|screenLayout|screenSize|smallestScreenSize|keyboard|keyboardHidden|navigation"
            android:exported="true"
            android:launchMode="singleTask"
            android:screenOrientation="sensorLandscape">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
""",
        encoding="utf-8",
    )

    (cpp_dir / "nativeport_jni.cpp").write_text(
        """#include <jni.h>
#include <SDL.h>

extern "C" {
JNIEXPORT void JNICALL Java_org_libsdl_app_NativePortBridge_nativeSendKeyEvent(
        JNIEnv* env, jclass clazz, jint scancode, jboolean pressed) {
    SDL_Event ev{};
    ev.type = pressed ? SDL_KEYDOWN : SDL_KEYUP;
    ev.key.state = pressed ? SDL_PRESSED : SDL_RELEASED;
    ev.key.keysym.scancode = static_cast<SDL_Scancode>(scancode);
    ev.key.keysym.sym = SDL_GetKeyFromScancode(ev.key.keysym.scancode);
    SDL_PushEvent(&ev);
}
JNIEXPORT void JNICALL Java_org_libsdl_app_NativePortBridge_nativeSendMouseMotion(
        JNIEnv* env, jclass clazz, jint dx, jint dy) {
    SDL_Event ev{};
    ev.type = SDL_MOUSEMOTION;
    ev.motion.xrel = dx;
    ev.motion.yrel = dy;
    SDL_PushEvent(&ev);
}
JNIEXPORT void JNICALL Java_org_libsdl_app_NativePortBridge_nativeSendMouseButton(
        JNIEnv* env, jclass clazz, jint button, jboolean pressed) {
    SDL_Event ev{};
    ev.type = pressed ? SDL_MOUSEBUTTONDOWN : SDL_MOUSEBUTTONUP;
    ev.button.button = static_cast<Uint8>(button);
    ev.button.state = pressed ? SDL_PRESSED : SDL_RELEASED;
    ev.button.clicks = 1;
    SDL_PushEvent(&ev);
}
}
""",
        encoding="utf-8",
    )

    (sdl_java_dest / "NativePortBridge.java").write_text(
        """package org.libsdl.app;
public final class NativePortBridge {
    private NativePortBridge() {}
    public static native void nativeSendKeyEvent(int scancode, boolean pressed);
    public static native void nativeSendMouseMotion(int dx, int dy);
    public static native void nativeSendMouseButton(int button, boolean pressed);
}
""",
        encoding="utf-8",
    )

    (java_pkg_dir / "TouchOverlayView.java").write_text(
        f"""package {package_name};

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.view.MotionEvent;
import android.view.View;
import org.libsdl.app.NativePortBridge;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

public class TouchOverlayView extends View {{
    private static class VirtualButton {{
        final String id, label;
        final int sdlScancode;
        float cxRatio, cyRatio, radiusDp;
        boolean pressed = false;
        VirtualButton(String id, String label, int sdlScancode, float cxRatio, float cyRatio, float radiusDp) {{
            this.id = id; this.label = label; this.sdlScancode = sdlScancode;
            this.cxRatio = cxRatio; this.cyRatio = cyRatio; this.radiusDp = radiusDp;
        }}
    }}
    private final List<VirtualButton> buttons = new ArrayList<>();
    private final Map<Integer, VirtualButton> pointerMap = new HashMap<>();
    private final Paint circlePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint strokePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint textPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private float joyCxRatio = 0.16f, joyCyRatio = 0.72f, joyKnobX = 0f, joyKnobY = 0f;
    private int joyPointerId = -1;
    private boolean upHeld = false, downHeld = false, leftHeld = false, rightHeld = false, editMode = false, draggingJoystick = false;
    private VirtualButton draggingButton = null;
    private final RectF editToggleRect = new RectF();
    private final SharedPreferences prefs;

    public TouchOverlayView(Context context, String preset) {{
        super(context);
        prefs = context.getSharedPreferences("nativeport_touch_layout", Context.MODE_PRIVATE);
        circlePaint.setStyle(Paint.Style.FILL);
        strokePaint.setStyle(Paint.Style.STROKE);
        strokePaint.setStrokeWidth(4f);
        textPaint.setColor(Color.WHITE);
        textPaint.setTextAlign(Paint.Align.CENTER);
        textPaint.setFakeBoldText(true);
        loadPreset(preset);
        loadSavedPositions();
    }}
    private void loadPreset(String preset) {{
        buttons.clear();
        if ("fps".equalsIgnoreCase(preset)) {{
            buttons.add(new VirtualButton("fire", "FIRE", -1, 0.86f, 0.68f, 36f));
            buttons.add(new VirtualButton("aim", "AIM", -3, 0.75f, 0.56f, 28f));
            buttons.add(new VirtualButton("jump", "JUMP", 44, 0.89f, 0.42f, 28f));
            buttons.add(new VirtualButton("reload", "R", 21, 0.74f, 0.80f, 25f));
            buttons.add(new VirtualButton("crouch", "CTRL", 224, 0.64f, 0.80f, 25f));
            buttons.add(new VirtualButton("menu", "ESC", 41, 0.50f, 0.08f, 20f));
        }} else if ("platformer".equalsIgnoreCase(preset)) {{
            buttons.add(new VirtualButton("jump", "JUMP", 44, 0.87f, 0.70f, 36f));
            buttons.add(new VirtualButton("dash", "DASH", 225, 0.74f, 0.76f, 30f));
            buttons.add(new VirtualButton("act", "ACT", 8, 0.86f, 0.44f, 28f));
            buttons.add(new VirtualButton("menu", "ESC", 41, 0.50f, 0.08f, 20f));
        }} else if ("strategy".equalsIgnoreCase(preset)) {{
            buttons.add(new VirtualButton("lclick", "L-CLK", -1, 0.85f, 0.72f, 34f));
            buttons.add(new VirtualButton("rclick", "R-CLK", -3, 0.73f, 0.76f, 30f));
            buttons.add(new VirtualButton("space", "PAUSE", 44, 0.88f, 0.45f, 26f));
            buttons.add(new VirtualButton("enter", "OK", 40, 0.74f, 0.48f, 26f));
        }} else {{
            buttons.add(new VirtualButton("atk", "ATK", -1, 0.86f, 0.68f, 36f));
            buttons.add(new VirtualButton("jump", "JUMP", 44, 0.74f, 0.76f, 30f));
            buttons.add(new VirtualButton("use", "USE", 8, 0.87f, 0.43f, 28f));
            buttons.add(new VirtualButton("dodge", "SHIFT", 225, 0.63f, 0.80f, 26f));
            buttons.add(new VirtualButton("menu", "ESC", 41, 0.50f, 0.08f, 20f));
        }}
    }}
    private void loadSavedPositions() {{
        joyCxRatio = prefs.getFloat("joy_x", joyCxRatio);
        joyCyRatio = prefs.getFloat("joy_y", joyCyRatio);
        for (VirtualButton b : buttons) {{
            b.cxRatio = prefs.getFloat("btn_" + b.id + "_x", b.cxRatio);
            b.cyRatio = prefs.getFloat("btn_" + b.id + "_y", b.cyRatio);
        }}
    }}
    private void savePositions() {{
        SharedPreferences.Editor ed = prefs.edit();
        ed.putFloat("joy_x", joyCxRatio); ed.putFloat("joy_y", joyCyRatio);
        for (VirtualButton b : buttons) {{
            ed.putFloat("btn_" + b.id + "_x", b.cxRatio);
            ed.putFloat("btn_" + b.id + "_y", b.cyRatio);
        }}
        ed.apply();
    }}
    private float dpToPx(float dp) {{ return dp * getResources().getDisplayMetrics().density; }}
    @Override protected void onDraw(Canvas canvas) {{
        super.onDraw(canvas);
        int w = getWidth(), h = getHeight();
        if (w == 0 || h == 0) return;
        float toggleSize = dpToPx(42f), margin = dpToPx(14f);
        editToggleRect.set(w - margin - toggleSize, margin, w - margin, margin + toggleSize);
        circlePaint.setColor(editMode ? Color.argb(210, 16, 185, 129) : Color.argb(120, 15, 23, 42));
        canvas.drawRoundRect(editToggleRect, dpToPx(12f), dpToPx(12f), circlePaint);
        strokePaint.setColor(Color.argb(200, 6, 182, 212));
        canvas.drawRoundRect(editToggleRect, dpToPx(12f), dpToPx(12f), strokePaint);
        textPaint.setTextSize(dpToPx(11f));
        canvas.drawText(editMode ? "SAVE" : "EDIT", editToggleRect.centerX(), editToggleRect.centerY() + dpToPx(4f), textPaint);
        float joyCx = joyCxRatio * w, joyCy = joyCyRatio * h, joyRadius = dpToPx(56f);
        circlePaint.setColor(Color.argb(75, 15, 23, 42));
        strokePaint.setColor(editMode ? Color.argb(220, 245, 158, 11) : Color.argb(160, 16, 185, 129));
        canvas.drawCircle(joyCx, joyCy, joyRadius, circlePaint);
        canvas.drawCircle(joyCx, joyCy, joyRadius, strokePaint);
        float knobX = joyPointerId != -1 ? joyKnobX : joyCx, knobY = joyPointerId != -1 ? joyKnobY : joyCy;
        circlePaint.setColor(Color.argb(150, 16, 185, 129));
        canvas.drawCircle(knobX, knobY, dpToPx(24f), circlePaint);
        for (VirtualButton b : buttons) {{
            float cx = b.cxRatio * w, cy = b.cyRatio * h, r = dpToPx(b.radiusDp);
            circlePaint.setColor(b.pressed ? Color.argb(180, 6, 182, 212) : Color.argb(95, 15, 23, 42));
            strokePaint.setColor(editMode ? Color.argb(220, 245, 158, 11) : Color.argb(175, 6, 182, 212));
            canvas.drawCircle(cx, cy, r, circlePaint);
            canvas.drawCircle(cx, cy, r, strokePaint);
            textPaint.setTextSize(dpToPx(12f));
            canvas.drawText(b.label, cx, cy + dpToPx(4f), textPaint);
        }}
    }}
    @Override public boolean onTouchEvent(MotionEvent event) {{
        int action = event.getActionMasked(), idx = event.getActionIndex(), pid = event.getPointerId(idx);
        float x = event.getX(idx), y = event.getY(idx);
        int w = Math.max(getWidth(), 1), h = Math.max(getHeight(), 1);
        if (action == MotionEvent.ACTION_DOWN || action == MotionEvent.ACTION_POINTER_DOWN) {{
            if (editToggleRect.contains(x, y)) {{
                editMode = !editMode; if (!editMode) savePositions(); invalidate(); return true;
            }}
            if (editMode) {{
                if (Math.hypot(x - joyCxRatio * w, y - joyCyRatio * h) <= dpToPx(64f)) {{ draggingJoystick = true; return true; }}
                for (VirtualButton b : buttons) if (Math.hypot(x - b.cxRatio * w, y - b.cyRatio * h) <= dpToPx(b.radiusDp + 10f)) {{ draggingButton = b; return true; }}
                return true;
            }}
            if (joyPointerId == -1 && Math.hypot(x - joyCxRatio * w, y - joyCyRatio * h) <= dpToPx(72f)) {{
                joyPointerId = pid; updateJoystick(x, y, joyCxRatio * w, joyCyRatio * h); invalidate(); return true;
            }}
            for (VirtualButton b : buttons) if (Math.hypot(x - b.cxRatio * w, y - b.cyRatio * h) <= dpToPx(b.radiusDp + 8f)) {{
                b.pressed = true; pointerMap.put(pid, b); dispatchButton(b, true); invalidate(); return true;
            }}
            return false;
        }}
        if (action == MotionEvent.ACTION_MOVE) {{
            if (editMode) {{
                if (draggingJoystick) {{ joyCxRatio = Math.max(0.08f, Math.min(0.92f, event.getX() / w)); joyCyRatio = Math.max(0.12f, Math.min(0.90f, event.getY() / h)); invalidate(); }}
                else if (draggingButton != null) {{ draggingButton.cxRatio = Math.max(0.06f, Math.min(0.94f, event.getX() / w)); draggingButton.cyRatio = Math.max(0.08f, Math.min(0.92f, event.getY() / h)); invalidate(); }}
                return true;
            }}
            if (joyPointerId != -1) {{
                int jIdx = event.findPointerIndex(joyPointerId);
                if (jIdx != -1) {{ updateJoystick(event.getX(jIdx), event.getY(jIdx), joyCxRatio * w, joyCyRatio * h); invalidate(); return true; }}
            }}
            return !pointerMap.isEmpty();
        }}
        if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_POINTER_UP || action == MotionEvent.ACTION_CANCEL) {{
            if (editMode) {{ draggingJoystick = false; draggingButton = null; return true; }}
            if (pid == joyPointerId) {{ joyPointerId = -1; releaseJoystickKeys(); invalidate(); return true; }}
            VirtualButton b = pointerMap.remove(pid);
            if (b != null) {{ b.pressed = false; dispatchButton(b, false); invalidate(); return true; }}
        }}
        return false;
    }}
    private void dispatchButton(VirtualButton b, boolean pressed) {{
        if (b.sdlScancode < 0) NativePortBridge.nativeSendMouseButton(-b.sdlScancode, pressed);
        else NativePortBridge.nativeSendKeyEvent(b.sdlScancode, pressed);
    }}
    private void updateJoystick(float x, float y, float cx, float cy) {{
        float maxR = dpToPx(50f), dx = x - cx, dy = y - cy, dist = (float) Math.hypot(dx, dy);
        if (dist > maxR) {{ dx = dx / dist * maxR; dy = dy / dist * maxR; }}
        joyKnobX = cx + dx; joyKnobY = cy + dy;
        float dead = dpToPx(14f);
        boolean u = dy < -dead, d = dy > dead, l = dx < -dead, r = dx > dead;
        if (u != upHeld) {{ upHeld = u; NativePortBridge.nativeSendKeyEvent(26, u); }}
        if (d != downHeld) {{ downHeld = d; NativePortBridge.nativeSendKeyEvent(22, d); }}
        if (l != leftHeld) {{ leftHeld = l; NativePortBridge.nativeSendKeyEvent(4, l); }}
        if (r != rightHeld) {{ rightHeld = r; NativePortBridge.nativeSendKeyEvent(7, r); }}
    }}
    private void releaseJoystickKeys() {{
        if (upHeld) {{ upHeld = false; NativePortBridge.nativeSendKeyEvent(26, false); }}
        if (downHeld) {{ downHeld = false; NativePortBridge.nativeSendKeyEvent(22, false); }}
        if (leftHeld) {{ leftHeld = false; NativePortBridge.nativeSendKeyEvent(4, false); }}
        if (rightHeld) {{ rightHeld = false; NativePortBridge.nativeSendKeyEvent(7, false); }}
    }}
}}
""",
        encoding="utf-8",
    )

    gyro_flag = "true" if enable_gyro else "false"
    touch_flag = "true" if touch_enabled else "false"
    (java_pkg_dir / "MainActivity.java").write_text(
        f"""package {package_name};
import android.content.Context;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.os.Bundle;
import android.view.ViewGroup;
import android.widget.FrameLayout;
import org.libsdl.app.NativePortBridge;
import org.libsdl.app.SDLActivity;

public class MainActivity extends SDLActivity implements SensorEventListener {{
    private SensorManager sensorManager;
    private Sensor gyroSensor;
    private final boolean enableGyro = {gyro_flag};
    private final boolean enableTouch = {touch_flag};
    @Override protected String[] getLibraries() {{ return new String[] {{ "SDL2", "openal", "GL", "main" }}; }}
    @Override protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        if (enableTouch && mLayout != null) {{
            mLayout.addView(new TouchOverlayView(this, "{touch_preset}"),
                new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        }}
        if (enableGyro) {{
            sensorManager = (SensorManager) getSystemService(Context.SENSOR_SERVICE);
            if (sensorManager != null) gyroSensor = sensorManager.getDefaultSensor(Sensor.TYPE_GYROSCOPE);
        }}
    }}
    @Override protected void onResume() {{
        super.onResume();
        if (enableGyro && sensorManager != null && gyroSensor != null)
            sensorManager.registerListener(this, gyroSensor, SensorManager.SENSOR_DELAY_GAME);
    }}
    @Override protected void onPause() {{
        super.onPause();
        if (sensorManager != null) sensorManager.unregisterListener(this);
    }}
    @Override public void onSensorChanged(SensorEvent event) {{
        if (event.sensor.getType() == Sensor.TYPE_GYROSCOPE) {{
            int dx = Math.round(-event.values[1] * 18f), dy = Math.round(-event.values[0] * 18f);
            if (dx != 0 || dy != 0) NativePortBridge.nativeSendMouseMotion(dx, dy);
        }}
    }}
    @Override public void onAccuracyChanged(Sensor sensor, int accuracy) {{}}
}}
""",
        encoding="utf-8",
    )
    (cpp_dir / "CMakeLists.txt").write_text(cmake_content, encoding="utf-8")


def extract_error_context(build_output: str, src_root: Path) -> str:
    lines = build_output.splitlines()
    err_lines = [ln for ln in lines if "error:" in ln.lower() or "cmake error" in ln.lower() or "undefined reference" in ln.lower()]
    tail = "\n".join(lines[-120:])
    snippets: list[str] = []
    seen_files: set[str] = set()
    for ln in err_lines[:10]:
        m = re.search(r"([^\s:]+\.(?:c|cc|cpp|cxx|h|hpp)):(\d+)", ln)
        if m:
            fpath = Path(m.group(1))
            lineno = int(m.group(2))
            if str(fpath) not in seen_files and fpath.exists():
                seen_files.add(str(fpath))
                f_lines = fpath.read_text(encoding="utf-8", errors="ignore").splitlines()
                start, end = max(0, lineno - 15), min(len(f_lines), lineno + 15)
                snippets.append(f"--- {fpath} (line {lineno}) ---\n" + "\n".join(f"{i+1}: {f_lines[i]}" for i in range(start, end)))
    return f"COMPILER ERRORS:\n{chr(10).join(err_lines[:25])}\n\nBUILD TAIL:\n{tail}\n\nSOURCE CONTEXT:\n{chr(10).join(snippets)}"


def self_healing_build(client: Any, src_root: Path) -> Path:
    cmake_path = ANDROID_PROJ_DIR / "app" / "src" / "main" / "cpp" / "CMakeLists.txt"
    max_attempts = 4
    for attempt in range(1, max_attempts + 1):
        print(f"\n--- Compilation Attempt {attempt}/{max_attempts} ---", flush=True)
        proc = run_cmd(["gradle", "assembleRelease", "--no-daemon"], cwd=ANDROID_PROJ_DIR, check=False)
        if proc.returncode == 0:
            apk_candidates = list((ANDROID_PROJ_DIR / "app" / "build" / "outputs" / "apk" / "release").glob("*.apk"))
            if apk_candidates:
                DIST_DIR.mkdir(parents=True, exist_ok=True)
                out_apk = DIST_DIR / "app-release-unsigned.apk"
                shutil.copy2(apk_candidates[0], out_apk)
                return out_apk
        if attempt == max_attempts:
            raise RuntimeError("Compilation failed after 4 AI self-healing attempts.")
        log_stage(4, f"AI Auto-Patching Compiler Errors (Attempt {attempt})")
        if client is None:
            raise RuntimeError("Compilation failed and GEMINI_API_KEY is not configured for AI self-healing.")
        err_ctx = extract_error_context(proc.stdout or "", src_root)
        current_cmake = cmake_path.read_text(encoding="utf-8", errors="ignore")
        fix_prompt = f"""Diagnose Android NDK build errors and return JSON:
{{"diagnosis": "...", "cmake_override": "...", "patches": [{{"file": "...", "search": "...", "replace": "..."}}]}}
Current CMakeLists.txt:
```cmake
{current_cmake}
```
{err_ctx}"""
        fix_plan = call_gemini_json(client, fix_prompt, {"diagnosis": "", "cmake_override": "", "patches": []})
        print(f"[AI DIAGNOSIS] {fix_plan.get('diagnosis', '')}", flush=True)
        cmake_override = fix_plan.get("cmake_override", "").strip()
        if cmake_override:
            cmake_path.write_text(cmake_override, encoding="utf-8")
        apply_patches(src_root, fix_plan.get("patches", []))
    raise RuntimeError("Unexpected termination of build loop.")


def main() -> int:
    source_type = os.environ.get("INPUT_SOURCE_TYPE", "github").strip()
    source_path_or_url = os.environ.get("INPUT_SOURCE_PATH_OR_URL", "").strip()
    game_name = os.environ.get("INPUT_GAME_NAME", "NativePort Game").strip()
    package_name = os.environ.get("INPUT_PACKAGE_NAME", "com.nativeport.game").strip()
    target_arch = os.environ.get("INPUT_TARGET_ARCH", "arm64-v8a").strip()
    graphics_backend = os.environ.get("INPUT_GRAPHICS_BACKEND", "auto").strip()
    touch_enabled = os.environ.get("INPUT_TOUCH_ENABLED", "true").lower() == "true"
    touch_preset = os.environ.get("INPUT_TOUCH_PRESET", "action").strip()
    enable_gyro = os.environ.get("INPUT_ENABLE_GYRO", "false").lower() == "true"
    icon_path = os.environ.get("INPUT_ICON_PATH", "").strip()

    log_stage(1, "Analyzing Source & Dependencies")
    src_root = acquire_source(source_type, source_path_or_url)
    scan = scan_project_tree(src_root)
    print(f"Found {len(scan['c_cpp_files'])} C/C++ files, entry points: {scan['entry_points']}", flush=True)
    if not scan["c_cpp_files"]:
        raise RuntimeError("No C/C++ source files found in the provided archive or repository.")
    apply_desktop_compatibility_shims(src_root, graphics_backend)

    log_stage(2, "Injecting Android NDK Wrapper & Touch Overlay")
    client = get_gemini_client()
    plan = generate_ai_port_plan(client, src_root, scan, graphics_backend)
    apply_patches(src_root, plan.get("patches", []))
    cmake_content = plan.get("cmake_content") or build_default_android_cmake(src_root, scan, graphics_backend)
    generate_android_project(
        game_name=game_name, package_name=package_name, target_arch=target_arch,
        touch_enabled=touch_enabled, touch_preset=touch_preset, enable_gyro=enable_gyro,
        icon_path=icon_path, cmake_content=cmake_content,
    )

    log_stage(3, "Compiling Native C/C++ Libraries (ARM64)")
    self_healing_build(client, src_root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
