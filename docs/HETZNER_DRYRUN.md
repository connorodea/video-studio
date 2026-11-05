# Hetzner dry run: ship and run the render image on HetznerVS

**Status: nothing in this file has been run on the host.** Only read-only checks were made (`docker info`, `df -h`,
`free -h`, `docker ps`, `docker images`, `docker stats --no-stream`, `docker network ls`, `uptime`, `ls -ld /srv`).
Run the steps below one at a time, from the Mac that holds the image, and stop at any surprise.

## What the host looked like (read-only, 2026-11-05)

| Item | Value |
|---|---|
| Login | `ssh HetznerVS` as `root` |
| OS / CPU / RAM | Ubuntu 24.04, aarch64, 4 CPUs, 7.5 GB (about 1.3 GB in use) |
| Docker | 29.9.3, root dir `/var/lib/docker`, storage driver `overlayfs`, cgroup v2 |
| Disk | `/dev/sda1` 75 GB, 53 GB used, **19 GB free** (one filesystem for `/`, `/var/lib/docker`, `/srv`, `/tmp`) |
| Running | 9 containers, all `video-studio-*` (web, api, worker, postgres, redis, 4 monitoring); load average 0.1 |
| Networks | `bridge`, `host`, `none`, `video-studio_default`, `video-studio-monitoring` |
| `/srv` | exists, empty, `root:root 755` |

## Step 0. Preflight (read-only)

```
ssh HetznerVS 'docker image ls animationunlimited-render; ls -ld /srv/animationunlimited; df -h /; free -h; docker ps --format "{{.Names}}"'
```

Expect: no `animationunlimited-render` image, `/srv/animationunlimited` does not exist, at least 19 GB free, the 9
`video-studio-*` containers. Write the container list down; compare it after every step.

## Step 1. Send the image

```
docker save animationunlimited-render:0.1 | gzip -1 | ssh HetznerVS docker load
```

- Sends about 362 MB (measured: `docker save | gzip -1 | wc -c` = 361,928,571 bytes). `docker load` reads gzip as is.
- Disk on the host: about **+1.4 GB** under `/var/lib/docker` (what `docker images` reports on the Mac).
- Adds one image tag. It does not start a container, create a network, or change an existing image or container.
- Check: `ssh HetznerVS 'docker images animationunlimited-render --format "{{.Repository}}:{{.Tag}} {{.Size}}"'`
- **Undo:** `ssh HetznerVS docker rmi animationunlimited-render:0.1` (frees the layers that no other image uses).

## Step 2. Create the job folder

```
ssh HetznerVS mkdir -p /srv/animationunlimited/jobs
```

- Disk: 8 KB. Touches only the new `/srv/animationunlimited`.
- **Undo:** `ssh HetznerVS rmdir /srv/animationunlimited/jobs /srv/animationunlimited` (works only while empty).

## Step 3. One test render (2 beats, no paid API)

On the Mac:

```
python3 docker/opentoonz/make_test_job.py /tmp/au-test-job
rsync -az --exclude=toonz/ --exclude=silent.mp4 --exclude='*.mp4' --exclude=mix.wav --exclude=frames.txt /tmp/au-test-job/ HetznerVS:/srv/animationunlimited/jobs/au-test-job/
ssh HetznerVS 'docker run --rm --pull never --name au-render-au-test-job --cpus 2 --cpu-shares 256 --memory 3g --pids-limit 512 --network none -v /srv/animationunlimited/jobs/au-test-job:/work animationunlimited-render:0.1 au render /work --backend opentoonz'
rsync -az --exclude=silent.mp4 --include='*.mp4' --include=thumbnail.png --include=youtube.json --include=captions.srt --exclude='*' HetznerVS:/srv/animationunlimited/jobs/au-test-job/ /tmp/au-test-job/
ffprobe -v error -show_entries stream=codec_name,width,height,nb_frames -of compact /tmp/au-test-job/test-render-two-beats.mp4
```

(The `rsync` and `docker run` lines are what `au render /tmp/au-test-job --backend remote` runs; that is the second test,
once the first passes.)

Expect: the same output as in `docs/OPENTOONZ_SERVER.md` section 2 (`188 frames`, about 1 minute on 2 CPUs), a 688 KB MP4.
While it runs, in a second terminal (read-only): `ssh HetznerVS 'docker stats --no-stream; uptime'`. The 9 `video-studio-*`
containers must keep their CPU and memory and stay `Up`.

- Disk on the host for the test: about 16 MB in `/srv/animationunlimited/jobs/au-test-job` (the container is removed by `--rm`).
- **Undo:** `ssh HetznerVS rm -rf /srv/animationunlimited/jobs/au-test-job` (files are owned by root, the same user as the login).
- Full-run test after it passes: `au render /tmp/au-test-job --backend remote`.

## Expected disk use

| What | Size |
|---|---|
| Image (Step 1) | +1.4 GB |
| Test job (Step 3) | 16 MB |
| A real video | about 90 MB per second of video as PNG frames and drawings (estimate from typical 2-3 MB painterly PNGs; **not measured**) |

The last row is the limit: 19 GB free allows about 3 minutes of video. Do not render a 10-minute video there until frames
are rendered and encoded in chunks. Empty a finished job with `ssh HetznerVS rm -rf /srv/animationunlimited/jobs/<slug>/toonz`.

## Does anything touch video-studio?

No. Every command above is listed here; check this against them:

| Concern | Answer |
|---|---|
| Existing containers | Never stopped, restarted, exec'd into, or inspected beyond `docker ps`/`docker stats`. The only `docker run` starts a new container named `au-render-<job>`, removed by `--rm`. |
| Networks | `--network none`: the render joins no network, publishes no port, and cannot reach postgres/redis/api. No `docker network` command is run. |
| Volumes | No named volume. One bind mount: `/srv/animationunlimited/jobs/<job>` only. `/var/lib/docker/volumes` is not used. |
| Compose files / nginx | Not read, written or reloaded. No `docker compose` command anywhere. |
| Images | One new tag, `animationunlimited-render:0.1`. No `prune`, no `rmi` of anything else. Undo removes only that tag. |
| CPU | `--cpus 2` (of 4) and `--cpu-shares 256` (a quarter of the default 1024): video-studio wins any contention. |
| Memory | `--memory 3g` hard cap (one sample during the test showed 0.6 GB). If the cap is hit the render container is killed, not a neighbour. |
| Processes | `--pids-limit 512`. |
| Disk | The one shared resource. 19 GB free; see the table above. |

Residual risk: all of it shares one disk and one kernel. A very long render could fill the disk, and a full disk would
hurt video-studio. That is why the disk figure above is the first limit to respect.
