#!/usr/bin/env python3
"""Ships on Sentinel-1 with the trained model of the Allen Institute for AI (Skylight), for Giám sát biển.

Model: Faster R-CNN of https://github.com/allenai/vessel-detection-sentinels (code under the Apache License 2.0; the
network below is rewritten from its src/models/frcnn_cmp2.py). Its input is VH and VV of an image, plus the same area
on other days: what is there every day is rather a structure than a ship.

Runs in the ai environment, started by sea_monitor.py, which has no PyTorch. It answers requests until its input is
closed: one JSON line in, {"images": [.npy uint8 (2, rows, columns), the one to search first], "sea": .npy bool};
one JSON line out, {"ships": [[column, row, score], ...]} or {"error": text}. On the CPU only.
"""

import argparse
import json
import os
import queue
import sys
import threading

import numpy as np

TILE, OVERLAP = 1600, 160  # pixels
LOWEST = 0.05
CLOSEST = 10  # pixels between two ships: the same one is often found twice


def build(path):
    import torch
    from torch import nn
    from torchvision.models.detection.faster_rcnn import FasterRCNN
    from torchvision.models.detection.image_list import ImageList
    from torchvision.ops.feature_pyramid_network import FeaturePyramidNetwork, LastLevelMaxPool

    def down(a, b):
        return nn.Sequential(nn.Conv2d(a, b, 4, stride=2, padding=1), nn.ReLU(), nn.Conv2d(b, b, 3, padding=1),
                             nn.BatchNorm2d(b, eps=1e-3), nn.ReLU())

    class Encoder(nn.Module):
        def __init__(self):
            super().__init__()
            self.down1, self.down2, self.down3 = down(2, 32), down(32, 64), down(64, 128)
            self.down4, self.down5 = down(128, 256), down(256, 512)
            self.features = nn.Sequential(nn.Conv2d(512, 512, 3, padding=1), nn.ReLU(),
                                          nn.Conv2d(512, 512, 3, padding=1), nn.ReLU(),
                                          nn.Conv2d(512, 512, 3, padding=1))

        def forward(self, x):
            d2 = self.down2(self.down1(x))
            d3 = self.down3(d2)
            d4 = self.down4(d3)
            return {"0": d2, "1": d3, "2": d4, "3": self.features(self.down5(d4))}

    class Backbone(nn.Module):
        out_channels = 256

        def __init__(self):
            super().__init__()
            self.backbone = Encoder()
            self.fpn = FeaturePyramidNetwork([128, 256, 512, 1024], 256, extra_blocks=LastLevelMaxPool())

        def forward(self, x):
            first, *others = (self.backbone(x[:, i:i + 2]) for i in range(0, x.shape[1], 2))
            merged = {}
            for key, value in first.items():
                history = torch.zeros_like(value)
                if others:
                    history = torch.stack([o[key] for o in others]).amax(0)
                merged[key] = torch.cat([value, history], 1)
            return self.fpn(merged)

    top = 1000 * TILE * TILE // 800 // 800
    model = FasterRCNN(Backbone(), 11, box_detections_per_img=top // 10, rpn_pre_nms_top_n_test=top,
                       rpn_post_nms_top_n_test=top)
    state = torch.load(path, map_location="cpu", weights_only=True)
    prefix = "faster_rcnn."  # the file holds the backbone twice
    model.load_state_dict({k[len(prefix):]: v for k, v in state.items() if k.startswith(prefix)})
    model.eval()

    def detect(tile):
        """Boxes and scores on a uint8 (channels, rows, columns) image whose sides are multiples of 32."""
        with torch.inference_mode():
            x = torch.from_numpy(tile).float()[None] / 255
            images = ImageList(x, [x.shape[2:]])
            features = model.backbone(x)
            proposals, _ = model.rpn(images, features)
            found = model.roi_heads(features, proposals, images.image_sizes)[0][0]
        return found["boxes"].numpy(), found["scores"].numpy()

    return detect


def tiles(size):
    """Starts of the tiles along a side."""
    if size <= TILE:
        return [0]
    count = 1 + -(-(size - TILE) // (TILE - OVERLAP))
    return sorted({round(v) for v in np.linspace(0, size - TILE, count)})


def search(detect, images, sea):
    """[[column, row, score]] best first, one per ship, on the sea."""
    height, width = sea.shape
    found = []
    for y in tiles(height):
        for x in tiles(width):
            window = np.s_[y:y + TILE, x:x + TILE]
            if not sea[window].any():
                continue
            part = np.concatenate([np.asarray(image[(slice(None), *window)]) for image in images])
            if not part[:2].any():
                continue
            rows, columns = part.shape[1:]
            boxes, scores = detect(np.pad(part, ((0, 0), (0, -rows % 32), (0, -columns % 32))))
            for (x0, y0, x1, y1), score in zip(boxes, scores):
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                # A ship cut by the edge of a tile is whole in the next one
                inner = all(start == 0 or p >= OVERLAP / 4 for start, p in ((x, cx), (y, cy))) and all(
                    start + TILE >= side or p <= TILE - OVERLAP / 4 for start, p, side in ((x, cx, width), (y, cy, height)))
                column, row = float(x + cx), float(y + cy)
                if score >= LOWEST and inner and row < height and column < width and sea[int(row), int(column)]:
                    found.append([column, row, float(score)])
    kept = []
    for ship in sorted(found, key=lambda s: -s[2]):
        if all((ship[0] - k[0]) ** 2 + (ship[1] - k[1]) ** 2 > CLOSEST ** 2 for k in kept):
            kept.append(ship)
    return kept


def main():
    parser = argparse.ArgumentParser(description="Ships on Sentinel-1 (AI model)")
    parser.add_argument("--model", required=True)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    for name in ("stdin", "stdout"):
        getattr(sys, name).reconfigure(encoding="utf-8")
    import torch

    torch.set_num_threads(args.threads)

    def answer(**values):
        print(json.dumps(values), flush=True)

    detect = build(args.model)
    answer(ready=True)
    requests = queue.SimpleQueue()

    def listen():
        for line in sys.stdin:
            requests.put(line)
        os._exit(0)  # the monitoring has ended or was stopped: do not finish the image

    threading.Thread(target=listen, daemon=True).start()
    while True:
        try:
            request = json.loads(requests.get())
            images = [np.load(path, mmap_mode="r") for path in request["images"]]
            answer(ships=search(detect, images, np.load(request["sea"])))
        except Exception as e:
            answer(error=f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
