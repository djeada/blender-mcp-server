# Acquiring licensed assets

HDRIs, PBR texture sets and single-file models can come from a catalog instead of being made from scratch. Two actions of `blender_pipeline_library` do this, in two separate steps:

- `find` searches a provider and returns candidates with their license, authors, source page and preview link. It downloads nothing.
- `acquire` downloads one asset, checks it, and registers it as a [project resource](pipelines.md) that keeps its license and provenance. It never runs unless you name the asset and accept its license.

Everything is off until you turn the network on. Without it, a manifest of files you already have still works, and a project that already holds an acquired asset never needs the network again.

```
blender_pipeline_library(project=..., action="find", query="red brick wall",
                         data={"provider": "polyhaven", "asset_type": "texture"})
blender_pipeline_library(project=..., action="acquire", id="brick-wall",
                         data={"provider": "polyhaven", "asset": "brick_wall_001",
                               "resolution": "1k", "accept_license": "CC0-1.0"})
```

The second call returns the new resource, where every file now lives, and a `use_with` entry naming the existing tool and arguments that use it:

| Asset | Registered as | Use it with |
|---|---|---|
| HDRI | `texture` resource, role `file` | `blender_world_set(mode="environment", filepath=...)` |
| PBR texture set | `material` resource, roles `base_color`, `roughness`, `normal`, `ao`, `height`, `metallic` | `blender_material_set_texture_set` (normals are OpenGL, AO multiplies, height bumps) |
| Model | `mesh` resource, role `file` | `blender_import_file` |

Acquisition never builds anything in Blender. It puts verified files in the project; the existing validated tools use them.

## Turning the network on

The network is off by default, and the policy decides. In the shared [policy file](policy.md):

```json
{
  "allow_network": true,
  "allowed_licenses": ["CC0-1.0", "CC-BY-4.0"],
  "network_hosts": ["assets.example.org"],
  "max_download_bytes": 268435456,
  "download_timeout": 60,
  "output_roots": ["/home/me/game-assets"]
}
```

| Setting | Default | Meaning |
|---|---|---|
| `allow_network` | `false` | Without it nothing connects, whatever the arguments say |
| `allowed_licenses` | `["CC0-1.0"]` | SPDX ids that may be acquired. Anything else is refused, including attribution licenses until you list them |
| `network_hosts` | none | Extra hosts a manifest may download from, as bare host names. Providers add their own |
| `max_download_bytes` | 256 MiB | One file, or all the files of one asset |
| `download_timeout` | 60 s | Per request; a download is also stopped when it takes three times that overall |

With no policy file, `BLENDER_MCP_ALLOW_NETWORK=1` turns the network on and nothing else changes. When a policy file exists, the file decides and the variable is ignored.

`find` needs `pipeline.read` and `acquire` needs `pipeline.write` when the policy uses `allowed_commands`. The project and any manifest must be under `output_roots`.

## Providers

**`polyhaven`** is [Poly Haven](https://polyhaven.com/license). Every asset there is CC0. It serves HDRIs (`hdr` or `exr`) and texture sets (`jpg` or `png`) at a resolution such as `1k`, `2k` or `4k`; the default format is `hdr` for HDRIs and `jpg` for textures. It talks to `api.polyhaven.com` and downloads from `dl.polyhaven.org`, and nowhere else. Its models are multi-file glTF, FBX or `.blend` bundles. They are listed as unsupported and not downloaded; use the manifest provider, or `blender_import_file` on files you hold.

**`manifest`** is a catalog you write. It is the way to use a library you curate, a studio server or a folder of purchased packs, and the offline option. Pass its absolute path as `data.manifest`.

```json
{
  "version": 1,
  "provider": "studio-library",
  "assets": [
    {
      "id": "brick_red",
      "title": "Red Brick",
      "type": "texture",
      "license": "CC0-1.0",
      "license_url": "https://example.org/license",
      "authors": ["A. Scanner"],
      "source_url": "https://example.org/brick_red",
      "tags": ["brick", "red"],
      "real_world_size_m": [2.0, 2.0],
      "variants": [
        {
          "resolution": "1k",
          "format": "png",
          "files": {
            "base_color": {"path": "brick/diffuse_1k.png", "sha256": "..."},
            "roughness": {"path": "brick/rough_1k.png", "sha256": "..."},
            "normal": {"path": "brick/normal_1k.png", "sha256": "..."}
          }
        }
      ]
    }
  ]
}
```

- A file is a `path` inside the manifest's folder or an `https` `url` on a host the policy allows. A `sha256` is required for every file.
- A variant may name a zip `archive` (with its own `sha256`) and give each file as a `member` of it.
- `type` is `hdri`, `texture` or `model`. For a model the single `file` role is a `.glb`, `.fbx`, `.obj` or `.usd*`.
- `attribution` is the credit line to show for licenses that need one.

## What is checked

- **Opt-in.** No request is made unless `allow_network` is on. `find` and `acquire` of a network provider fail with `permission_denied` before connecting.
- **Explicit acquisition.** Searching never downloads, and a candidate's preview is a link, never fetched. `acquire` needs `accept_license` to equal the asset's SPDX license id, so the license is read before the file is taken.
- **Licenses.** A license is matched to a known SPDX id (`CC0`, `CC BY 4.0` and similar spellings are recognized). An unknown or unrecognized license is never acquired, even if you pass it as `accept_license`. A recognized license that is not in `allowed_licenses` is refused, and the message lists the ones that are.
- **Hosts and transport.** `https` only, no credentials in the URL, no custom port, and a host must be on the provider's list or in `network_hosts`. Redirects are followed at most three times and each hop is checked again.
- **Size and time.** The content length is checked up front and the stream is counted as it arrives, so a server that omits or lies about its length still stops at the budget. A slow download is cut off.
- **Hashes.** A file is accepted only if its size and hash match what the provider or manifest published. A file with no published hash is refused before it is requested. Poly Haven publishes md5, which detects damage and mix-ups; it does not prove who made a file. Manifests use sha256, and the project records the sha256 of every file it keeps.
- **File types.** Images (`png`, `jpg`, `tif`, `webp`, `tga`, `bmp`, `hdr`, `exr`) and single-file models (`glb`, `fbx`, `obj`, `usd*`). `.blend` files can carry drivers and scripts, and `.gltf` points at other files, so neither is acquired. Nothing downloaded is ever executed.
- **Archives.** A zip is read only to extract the named members. The whole archive is refused if any entry has an absolute or drive path, climbs out with `..`, is a link or device, is encrypted, repeats a name, has a disallowed type, expands more than 200 times, or if there are more than 256 entries. Only the requested members are written.
- **Where files go.** Downloads are staged in `cache/downloads/<provider>/<asset>/<resolution>-<format>/` inside the project, then copied to the resource's own folder. Both are under the project, which must be under `output_roots`. A failed or refused download removes what it wrote and registers nothing.
- **Secrets.** Requests carry no cookies, keys or account data, only a generic `blender-mcp-server` user agent. Errors and results name a URL without its query string, and query values named like `key`, `token`, `secret`, `signature`, `auth`, `password` or `credential`, and `Authorization`, `Cookie` and `X-Api-Key` headers, are redacted from any text that is shown. A manifest URL may carry a key in its query; it is used for the request and is not stored in the project or cache, and the file's name comes from the URL path only.

## Provenance and attribution

Each acquired resource stores where it came from:

```json
{
  "license": "CC0-1.0",
  "source": "https://polyhaven.com/a/brick_wall_001",
  "data": {
    "provenance": {
      "provider": "polyhaven", "asset": "brick_wall_001", "title": "Brick Wall 001", "type": "texture",
      "authors": ["Dimitrios Savva", "Rob Tuytel"], "license": "CC0-1.0",
      "license_url": "https://polyhaven.com/license", "source_url": "https://polyhaven.com/a/brick_wall_001",
      "attribution": "...", "attribution_required": false, "resolution": "1k", "format": "jpg",
      "acquired_at": "2026-12-12T09:30:00Z"
    },
    "color_spaces": {"base_color": "sRGB", "roughness": "non-color", "normal": "non-color"}
  }
}
```

The files are hashed like any other resource, so `verify` reports a changed or missing copy, and a [template](pipelines.md) can mandate the resource by version and hash. For a license that requires credit (`CC-BY-*`), the result says so and carries the attribution text. Put it wherever the finished work is published; the server cannot do that for you.

Asking for the same asset again reuses the project's copy without a request, even with the network off. If the resource was removed but the downloaded files are still in the cache and every hash verifies, a network provider's asset is restored from the cache without a request; a damaged cache is downloaded again. A manifest's local files are copied again and checked against the manifest each time. Asking for an id that holds a different asset, or one whose files were modified, is refused rather than overwritten. Accepting the license is required every time a resource is created, including from the cache.

## Offline fallback

- Search an offline manifest: it needs no network and no policy change beyond `output_roots`.
- A project that has acquired an asset keeps its files, so its builds do not need the network. Copy `resources/` with any export.
- When a download fails, the error says whether to retry (`retryable`). A refused license or a failed hash is not retryable.
- With the network off, [procedural recipes](recipes.md) such as `layered-material`, `sky-weather` and `terrain-material` make materials and skies with no downloaded files at all.

## Limits

- Poly Haven models are not downloadable, because they are multi-file bundles.
- Hashes from a provider show a file arrived intact, not that the provider is honest. The host allowlist and verified TLS are what keep it to the right server.
- The server connects directly with verified TLS and ignores `HTTPS_PROXY`. Behind a proxy, fetch the files yourself and use a manifest.
- Only the two providers above exist. Another service needs its own provider, or a manifest of files you have fetched yourself.
- Resolution is your choice. Large sets are slow to download and heavy in Blender; the size budget applies to the whole asset.
- A live search returns the provider's ranking by the words in your query, not a visual match. Look at the `preview_url` before you acquire.
- Licenses are matched by name. If a provider publishes terms that need a lawyer, such as a custom license, list the SPDX id you are accepting in `allowed_licenses` yourself or do not acquire it.
