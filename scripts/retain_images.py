"""Keep an image reachable when rebuilding a tag referenced by an existing run."""

import json
import subprocess
from pathlib import Path


def retain_images(root: Path = Path("runs")) -> None:
    referenced = set()
    for path in root.glob("*/manifest.json"):
        images = json.loads(path.read_text())["metadata"].get("images", {})
        referenced.update(images.values())
    if not referenced:
        return
    for role in ("grader", "react", "gateway"):
        name = f"eval-harness-{role}"
        result = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", f"{name}:base"],
            capture_output=True,
            text=True,
        )
        image = result.stdout.strip()
        if result.returncode == 0 and image in referenced:
            tag = f"{name}:saved-{image.removeprefix('sha256:')}"
            subprocess.run(["docker", "image", "tag", image, tag], check=True)


if __name__ == "__main__":
    retain_images()
