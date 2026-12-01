"""Finish applying the renhdrum-eden patch 0001 on Eden after `git apply --reject`.
Run from the root of the Eden checkout."""
import json
import sys


def rd(p):
    with open(p, encoding="utf-8", newline="") as f:
        return f.read()


def wr(p, s):
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(s)


def fail(msg):
    print("FIX-UP FAILED:", msg)
    sys.exit(1)


# 1. cpmfile.json: add the sdl3-hdrumble package
p = "cpmfile.json"
s = rd(p)
if '"sdl3-hdrumble"' not in s:
    data = json.loads(s)
    entry = {
        "hash": "df5a323af7ac366661a3c0e887969c72584d232f3cc211419d59b0487b620b6b2859d4549c9e8df002ee489290062e466fcfddf7edc0872a37b1f2845e81c0f3",
        "min_version": "3.2.10",
        "package": "SDL3",
        "repo": "libsdl-org/SDL",
        "version": "release-3.4.8",
        "patches": ["0001-hdrumble.patch", "0002-hdrumble-idle-write.patch"],
    }
    new = {}
    for k, v in data.items():
        new[k] = v
        if k == "sdl3":
            new["sdl3-hdrumble"] = entry
    if "sdl3-hdrumble" not in new:
        new["sdl3-hdrumble"] = entry
    wr(p, json.dumps(new, indent=4, ensure_ascii=False) + "\n")

# 2. src/input_common/CMakeLists.txt
p = "src/input_common/CMakeLists.txt"
s = rd(p)
if "ENABLE_RENHDRUM" not in s:
    s = s.rstrip("\n") + """

if (ENABLE_RENHDRUM AND NOT ANDROID)
    target_compile_definitions(input_common PRIVATE ENABLE_RENHDRUM)
    target_include_directories(input_common PRIVATE ${PROJECT_SOURCE_DIR}/externals/renhdrum)
    if (RENHDRUM_SDL_PATCHES)
        target_compile_definitions(input_common PRIVATE RENHDRUM_SDL_HDRUMBLE)
    endif()
endif()
"""
    wr(p, s)

# 3. sdl_driver.h
p = "src/input_common/drivers/sdl_driver.h"
s = rd(p)
if "mutable std::mutex joystick_map_mutex;" not in s:
    if "    std::mutex joystick_map_mutex;" not in s:
        fail("joystick_map_mutex not found in sdl_driver.h")
    s = s.replace("    std::mutex joystick_map_mutex;",
                  "    mutable std::mutex joystick_map_mutex;", 1)
    wr(p, s)

# 4. sdl_driver.cpp
p = "src/input_common/drivers/sdl_driver.cpp"
s = rd(p)

if "renhdrum_pad.h" not in s:
    old = '#include "input_common/drivers/sdl_driver.h"\n'
    if old not in s:
        fail("sdl_driver.h include not found")
    s = s.replace(old, '#include "input_common/drivers/renhdrum_pad.h"\n' + old, 1)
if "<chrono>" not in s:
    s = s.replace("#include <array>\n", "#include <array>\n#include <chrono>\n", 1)
if "<vector>" not in s:
    s = s.replace("#include <array>\n", "#include <array>\n#include <vector>\n", 1)

if "mutable std::mutex renhdrum_mutex;" not in s:
    old = "    mutable std::mutex mutex;\n"
    if s.count(old) != 1:
        fail("expected exactly one mutex member, found %d" % s.count(old))
    s = s.replace(old, old + "\n    mutable std::mutex renhdrum_mutex;\n"
                  "    std::shared_ptr<RenHDrumPad> renhdrum;\n", 1)

NEW_INIT = """    // Created outside the map lock: see the lock-ordering note in CloseJoysticks
    auto renhdrum_pad = RenHDrumPad::Create(sdl_joystick, sdl_gamecontroller);

    // Motion sensors are enabled after the map lock is released
    std::shared_ptr<SDLJoystick> added;
    {
        std::scoped_lock lock{joystick_map_mutex};
        if (joystick_map.find(guid) == joystick_map.end()) {
            added = std::make_shared<SDLJoystick>(guid, 0, sdl_joystick, sdl_gamecontroller,
                                                  std::move(renhdrum_pad));
            PreSetController(added->GetPadIdentifier());
            SetBattery(added->GetPadIdentifier(),
                       added->GetBatteryLevel(battery_state, battery_percent));
            joystick_map[guid].emplace_back(added);
        } else {
            auto& joystick_guid_list = joystick_map[guid];
            const auto joystick_it =
                std::find_if(joystick_guid_list.begin(), joystick_guid_list.end(),
                             [](const auto& joystick) { return !joystick->GetSDLJoystick(); });
            if (joystick_it != joystick_guid_list.end()) {
                const int port = static_cast<int>(joystick_it - joystick_guid_list.begin());
                if (Common::ControllerProbes()) {
                    LOG_INFO(Input, "input: attach guid={} port={} name={} (reusing a freed slot)",
                             guid.RawString(), port, SDL_GetJoystickName(sdl_joystick));
                }
                added = *joystick_it;
                added->SetSDLJoystick(sdl_joystick, sdl_gamecontroller, std::move(renhdrum_pad));
            } else {
                const int port = static_cast<int>(joystick_guid_list.size());
                added = std::make_shared<SDLJoystick>(guid, port, sdl_joystick,
                                                      sdl_gamecontroller, std::move(renhdrum_pad));
                PreSetController(added->GetPadIdentifier());
                joystick_guid_list.emplace_back(added);
            }
            SetBattery(added->GetPadIdentifier(),
                       added->GetBatteryLevel(battery_state, battery_percent));
        }
    }
    added->EnableMotion();"""

if "RenHDrumPad::Create" not in s:
    i = s.find("void SDLDriver::InitJoystick(")
    if i < 0:
        fail("InitJoystick not found")
    marker = ("    std::scoped_lock lock{joystick_map_mutex};\n"
              "    if (joystick_map.find(guid) == joystick_map.end()) {")
    j = s.find(marker, i)
    if j < 0:
        fail("InitJoystick map section not found")
    k = s.find("\n}\n", j)
    if k < 0:
        fail("end of InitJoystick not found")
    s = s[:j] + NEW_INIT + s[k:]

old_close = ("void SDLDriver::CloseJoysticks() {\n"
             "    std::scoped_lock lock{joystick_map_mutex};\n"
             "    joystick_map.clear();\n}\n")
new_close = """void SDLDriver::CloseJoysticks() {
    // Destroyed after the map lock is released: a RenHDrum pad stops its rumble through
    // SDL on shutdown, and SDL's controller thread can hold the SDL joystick lock while
    // it waits for the map lock.
    decltype(joystick_map) closing;
    {
        std::scoped_lock lock{joystick_map_mutex};
        closing.swap(joystick_map);
    }
    closing.clear();
}
"""
if "closing.swap(joystick_map)" not in s:
    if old_close not in s:
        fail("CloseJoysticks not found in expected form")
    s = s.replace(old_close, new_close, 1)

wr(p, s)

s = rd(p)
for needle in ("RenHDrumPad::Create", "renhdrum_mutex",
               "closing.swap(joystick_map)", "renhdrum_pad.h"):
    if needle not in s:
        fail("sanity check failed: " + needle)
print("Patch fix-up complete.")
