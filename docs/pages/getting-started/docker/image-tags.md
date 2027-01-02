# Image Tags

Hassette ships as a Docker image hosted at `ghcr.io/nodejsmith/hassette` (GitHub Container Registry). Each tag combines a Hassette version and a Python version — for example, `0.39.0-py3.13`. That version is an example, not the current release.

The tag goes on the `image:` line of your `docker-compose.yml` from [Docker Setup](index.md).

## Which Tag to Use

For production, use a tag with a specific version number. Pick the newest `X.Y.Z-py3.NN` tag from the [package's tag list](https://github.com/NodeJSmith/hassette/pkgs/container/hassette).

```yaml
--8<-- "pages/getting-started/docker/snippets/tag-pinned-compose.yml"
```

A version-specific tag never changes — Docker downloads the same code every time.

For development, use `latest-py3.13`:

```yaml
--8<-- "pages/getting-started/docker/snippets/tag-latest-compose.yml"
```

`latest-py3.12`, `latest-py3.13`, `latest-py3.14`, and `latest-py3.15` track the most recent stable release. New features arrive on the next pull.

Python 3.12, 3.13, 3.14, and 3.15 are all supported. Replace `py3.13` in the tag with your preferred version.

!!! warning "Python 3.11 tags no longer update"
    Hassette dropped Python 3.11, so `latest-py3.11` stays on the last release that supported it. Pulling it again won't pick up new versions. Switch the tag to `py3.12` or later.

## Updating

If you pinned a version, first change the version in the `image:` line to the new release. Then run this in the directory containing your `docker-compose.yml`:

```sh
--8<-- "pages/getting-started/docker/snippets/docker-pull-update.sh"
```

`pull` fetches the new image. `up -d` restarts the container with it. Docker prints the download progress, then a `Started` line — check the logs afterward to confirm Hassette reconnected.

The command alone only picks up new releases for the supported `latest-py3.*` tags. A pinned tag pulls the same image again until you edit it.
