"""The routes of the bundle and the wheels that belong to each one; shared by the build and the installer."""

# The three routes of the installer and the pip platform tags that cover them.
ROUTES = {
    "windows-x64": {"platforms": ("win_amd64",), "sys_platform": "win32"},
    "macos-arm64": {"platforms": ("macosx_11_0_arm64",), "sys_platform": "darwin"},
    # pip does not expand an explicit manylinux tag to the older ones: list them, newest first.
    "linux-x86_64": {"platforms": ("manylinux_2_34_x86_64", "manylinux_2_28_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64"), "sys_platform": "linux"},
}
# Route names the build accepts, in the order they are listed in the help and the documentation.
PLATFORMS = tuple(ROUTES)


def select(platform=None):
    """Routes of a bundle: every supported one without a platform, else only the named platform's."""
    if platform is None:
        return ROUTES
    if platform not in ROUTES:
        raise ValueError(f"unsupported platform {platform!r}; expected one of: {', '.join(PLATFORMS)}")
    return {platform: ROUTES[platform]}


def wheel_platforms(name):
    """The platform tags of a wheel file name: pack_bin-1.0-cp312-cp312-manylinux_2_17_x86_64.whl -> {manylinux_2_17_x86_64}."""
    parts = name[: -len(".whl")].split("-")
    return set(parts[-1].split(".")) if len(parts) >= 5 else set()


def wanted(name, platform=None):
    """Whether a wheel belongs to the platform's bundle: every wheel without a platform, else its tags and pure Python ones."""
    if platform is None:
        return True
    tags = wheel_platforms(name)
    platforms = {tag for route in select(platform).values() for tag in route["platforms"]}
    # A pure Python wheel is tagged any and serves every platform.
    return "any" in tags or bool(tags & platforms)
