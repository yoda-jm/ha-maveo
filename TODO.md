# TODO

## Extract library to a separate PyPI package

**Context:** Home Assistant's [developer guidelines](https://developers.home-assistant.io/docs/api_lib_index/) require all API/protocol-specific code to live in a standalone PyPI package, not bundled inside `custom_components/`. The library files in `custom_components/maveo/api/` violate this rule.

**Target structure:**
- `maveo/`, with the files of `custom_components/maveo/api/` → published as a PyPI package (e.g. `python-maveo`)
- `custom_components/maveo/manifest.json` declares it as a requirement — HA installs it automatically
- No library files left inside `custom_components/maveo/`

**Steps:**
1. Move the files of `custom_components/maveo/api/` to `maveo/`, and add a `pyproject.toml` there to make it a proper Python package
2. Publish to PyPI (or use a git requirement during development)
3. Update `custom_components/maveo/manifest.json`:
   - Before PyPI: `"requirements": ["python-maveo@git+https://github.com/yoda-jm/ha-maveo.git@main#subdirectory=maveo"]`
   - After PyPI: `"requirements": ["python-maveo==x.y.z"]`
4. Update imports in the integration to use the installed package

**Why:**
- Required for HACS publication and HA code review compliance
- Makes the library independently reusable
