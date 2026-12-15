import collections
from genericpath import exists
import gzip
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import time as epochTime
import requests
import logging,coloredlogs
import shutil
import yaml
from datetime import datetime, timezone
import numpy as np
import math

from os import path, mkdir, listdir, remove, cpu_count
import os
from shutil import rmtree
from PIL import Image as PILImage

with open("config.yaml", 'r') as f:
    config = yaml.safe_load(f)
    api_key = config['API']['WEATHER_API_KEY']

radarType = "Radar-US"

OUTPUT_DIR = "radar/"

l = logging.getLogger(__name__)
coloredlogs_config = config['SYSTEM']['COLOREDLOGS'].copy()
coloredlogs_config['logger'] = l
coloredlogs.install(**coloredlogs_config)

upperLeftX,upperLeftY,lowerRightX,lowerRightY = 0,0,0,0
xStart,xEnd,yStart,yEnd = 0,0,0,0
imgW = 0
imgH = 0

import sys
sys.path.append("./py2lib")
sys.path.append("./radar")

# UTIL SHIT
class Point():
    def __init__(self, x, y):
        self.x = x
        self.y = y

class LatLong():
    def __init__(self, x, y):
        self.x = x
        self.y = y

class ImageBoundaries():
    def __init__(self, LowerLeftLong,LowerLeftLat,UpperRightLong,UpperRightLat,VerticalAdjustment,OGImgW,OGImgH,ImagesInterval,Expiration):
        self.LowerLeftLong = LowerLeftLong
        self.LowerLeftLat = LowerLeftLat
        self.UpperRightLong = UpperRightLong
        self.UpperRightLat = UpperRightLat

        self.VerticalAdjustment = VerticalAdjustment

        self.OGImgW = OGImgW
        self.OGImgH = OGImgH
        self.ImageInterval = ImagesInterval
        self.Expiration = Expiration

    def GetUpperRight(self) -> LatLong:
        return LatLong(
            x = self.UpperRightLat,
            y = self.UpperRightLong
        )

    def GetLowerLeft(self) -> LatLong:
        return LatLong(
            x = self.LowerLeftLat,
            y = self.LowerLeftLong
        )

    def GetUpperLeft(self) -> LatLong:
        return LatLong(
            x = self.UpperRightLat, y = self.LowerLeftLong
        )

    def GetLowerRight(self) -> LatLong:
        return LatLong(
            x = self.LowerLeftLat, y = self.UpperRightLong
        )
   
def WorldCoordinateToTile(coord: Point) -> Point:
    scale = 1 << 6

    return Point(
        x = math.floor(coord.x * scale / 256),
        y = math.floor(coord.y * scale / 256)
    )

def WorldCoordinateToPixel(coord: Point) -> Point:
    scale = 1 << 6

    return Point(
        x = math.floor(coord.x * scale),
        y = math.floor(coord.y * scale) 
    )

def LatLongProject(lat, long) -> Point:
    siny = math.sin(lat * math.pi / 180)
    siny = min(max(siny, -0.9999), 0.9999)

    return Point(
        x = 256 * (0.5 + long / 360),
        y = 256 * (0.5 - math.log((1 + siny) / (1 - siny)) / (4 * math.pi))
    )

def getValidTimestamps(boundaries):
    l.info("Getting radar timestamps...")
    url = "https://api.weather.com/v3/TileServer/series/productSet"
    with requests.get(url, params={"apiKey": api_key, "filter": "twcRadarMosaic"}, timeout=30) as response:
        if response.status_code != 200:
            raise RuntimeError(f"TWC radar inventory HTTP {response.status_code}")
        series = response.json()["seriesInfo"]["twcRadarMosaic"]["series"]
    now = int(epochTime.time())
    times = {int(item["ts"]) for item in series}
    valid = sorted((ts for ts in times if now - boundaries.Expiration < ts <= now
                    and ts % boundaries.ImageInterval == 0), reverse=True)[:36]
    if not valid:
        raise RuntimeError("TWC returned no current radar timestamps at the configured interval")
    return valid

def getLatestRadarTimestamp(boundaries):
    return getValidTimestamps(boundaries)[0]

def downloadRadarTile(url, p, fn):
    os.makedirs(p, exist_ok=True)
    target = os.path.join(p, fn)
    temp = target + ".part"
    normalized = target + ".normalized.part"

    def normalize(source):
        with PILImage.open(source) as image:
            image.load()
            size, fmt = image.size, image.format
            rgba = image.convert("RGBA")
            alpha = rgba.getchannel("A")
            rgb = rgba.convert("RGB")
            empty = alpha.getextrema()[1] == 0
            if size != (256, 256):
                if empty or (size == (1, 1) and rgb.getpixel((0, 0)) == (0, 0, 0)):
                    rgb = PILImage.new("RGB", (256, 256), (0, 0, 0))
                    l.debug(f"Expanded empty radar tile {fn}: {size}, {fmt}")
                elif size in ((128, 128), (512, 512), (1024, 1024)):
                    # A complete square tile at a different pixel density.
                    # Keep exact palette colours and clear only fully transparent pixels.
                    rgb.paste((0, 0, 0), (0, 0, *size), alpha.point(lambda a: 255 if a == 0 else 0))
                    rgb = rgb.resize((256, 256), PILImage.NEAREST)
                    l.debug(f"Resized radar tile {fn}: {size}, {fmt}")
                else:
                    raise ValueError(f"Unexpected radar tile {fn}: size={size}, format={fmt}, mode={image.mode}, alpha={alpha.getextrema()}")
            else:
                rgb.paste((0, 0, 0), (0, 0, 256, 256), alpha.point(lambda a: 255 if a == 0 else 0))
            rgb.save(normalized, format="PNG")
        os.replace(normalized, target)

    try:
        if os.path.isfile(target):
            try:
                normalize(target)
                return
            except (OSError, ValueError):
                os.remove(target)
        with requests.get(url, stream=True, timeout=(10, 30)) as response:
            if response.status_code != 200:
                raise RuntimeError(f"Radar tile {fn}: HTTP {response.status_code}")
            with open(temp, "wb") as out:
                for chunk in response.iter_content(65536):
                    out.write(chunk)
        normalize(temp)
    finally:
        for leftover in (temp, normalized):
            if os.path.exists(leftover):
                os.remove(leftover)

def getImageBoundaries() -> ImageBoundaries:
    seqDef = {
        "Radar-US": {
            "LowerLeftLong": -126.834935,
            "LowerLeftLat": 22.197152,
            "UpperRightLong": -65.178922,
            "UpperRightLat": 55.5894,
            "VerticalAdjustment": 1.1985928,
            "OriginalImageWidth": 4096,
            "OriginalImageHeight": 2460,
            "MaxImages": 36,
            "Gap": 4,
            "ImagesInterval": 300,
            "Expiration": 10800,
            "DeletePadding": 1800,
            "FileNameDateFormat": "yyyyMMddHHmm"
        },

		"SatRad-US": {
            "LowerLeftLong": -132.960807,
            "LowerLeftLat": 20.170198,
            "UpperRightLong": -56.707770,
            "UpperRightLat": 53.410859,
            "VerticalAdjustment": 1.0,
            "OriginalImageWidth": 1920,
            "OriginalImageHeight": 1080,
            "MaxImages": 16,
            "Gap": 4,
            "ImagesInterval": 90,
            "Expiration": 10800,
            "DeletePadding": 1800,
            "FileNameDateFormat": "yyyyMMddHHmm"
        },

        "Radar-PR": {
            "LowerLeftLong": -162.633484,
            "LowerLeftLat": 16.569253,
            "UpperRightLong": -151.702146,
            "UpperRightLat": 24.773036,
            "VerticalAdjustment": 1.199,
            "OriginalImageWidth": 1300,
            "OriginalImageHeight": 600,
            "MaxImages": 12,
            "Gap": 4,
            "ImagesInterval": 900,
            "Expiration": 10800,
            "DeletePadding": 1800,
            "FileNameDateFormat": "yyyyMMddHHmm"
        },

        "Radar-HI": {
            "LowerLeftLong": -73.427336,
            "LowerLeftLat": 14.558724,
            "UpperRightLong": -59.620365,
            "UpperRightLat": 21.826707,
            "VerticalAdjustment": 1.1985928,
            "OriginalImageWidth": 1500,
            "OriginalImageHeight": 1500,
            "MaxImages": 36,
            "Gap": 4,
            "ImagesInterval": 300,
            "Expiration": 10800,
            "DeletePadding": 1800,
            "FileNameDateFormat": "yyyyMMddHHmm"
        },

        "Radar-AK": {
            "LowerLeftLong": -178.505920,
            "LowerLeftLat": 51.379081,
            "UpperRightLong": -124.517227,
            "UpperRightLat": 71.504753,
            "VerticalAdjustment": 1.0175897,
            "OriginalImageWidth": 2000,
            "OriginalImageHeight": 1600,
            "MaxImages": 36,
            "Gap": 4,
            "ImagesInterval": 300,
            "Expiration": 10800,
            "DeletePadding": 1800,
            "FileNameDateFormat": "yyyyMMddHHmm"
        }
    }

    selected = seqDef[radarType]
    return ImageBoundaries(
        LowerLeftLong = selected['LowerLeftLong'],
        LowerLeftLat= selected['LowerLeftLat'],
        UpperRightLong= selected['UpperRightLong'],
        UpperRightLat= selected['UpperRightLat'],
        VerticalAdjustment= selected['VerticalAdjustment'],
        OGImgW= selected['OriginalImageWidth'],
        OGImgH= selected['OriginalImageHeight'],
        ImagesInterval= selected['ImagesInterval'],
        Expiration= selected['Expiration']
    )

def CalculateBounds(upperRight:LatLong, lowerLeft:LatLong, upperLeft:LatLong, lowerRight: LatLong):
    upperRightTile:Point = WorldCoordinateToTile(LatLongProject(upperRight.x, upperRight.y))
    lowerLeftTile:Point = WorldCoordinateToTile(LatLongProject(lowerLeft.x, lowerLeft.y))
    upperLeftTile:Point = WorldCoordinateToTile(LatLongProject(upperLeft.x, upperLeft.y))
    lowerRightTile:Point = WorldCoordinateToTile(LatLongProject(lowerRight.x,lowerRight.y))

    upperLeftPx:Point = WorldCoordinateToPixel(LatLongProject(upperLeft.x, upperLeft.y))
    lowerRightPx:Point = WorldCoordinateToPixel(LatLongProject(lowerRight.x,lowerRight.y))

    global upperLeftX,upperLeftY,lowerRightX,lowerRightY
    global xStart,xEnd,yStart,yEnd
    global imgW,imgH

    upperLeftX = upperLeftPx.x - upperLeftTile.x * 256
    upperLeftY = upperLeftPx.y - upperLeftTile.y * 256
    lowerRightX = lowerRightPx.x - upperLeftTile.x * 256
    lowerRightY = lowerRightPx.y - upperLeftTile.y * 256

    xStart = int(upperLeftTile.x)
    xEnd = int(upperRightTile.x)
    yStart = int(upperLeftTile.y)
    yEnd = int(lowerLeftTile.y)

    xTiles:int = xEnd - xStart
    yTiles:int = yEnd - yStart

    imgW = 256 * (xTiles + 1)
    imgH = 256 * (yTiles + 1)

COLOR_MAP = {
    # Rain colors
    (99 << 16) | (235 << 8) | 99: (64, 204, 85),    # lightest green
    (28 << 16) | (158 << 8) | 52: (0, 153, 0),      # med green
    (0 << 16) | (63 << 8) | 0: (0, 102, 0),         # darkest green
    (251 << 16) | (235 << 8) | 2: (191, 204, 85),   # yellow
    (238 << 16) | (109 << 8) | 2: (191, 153, 0),    # orange
    (210 << 16) | (11 << 8) | 6: (255, 51, 0),      # red-orange
    (169 << 16) | (5 << 8) | 3: (191, 51, 0),       # red
    (128 << 16) | (0 << 8) | 0: (64, 0, 0),         # dark red
    # Mix colors
    (255 << 16) | (160 << 8) | 207: (253, 130, 215),  # light purple
    (217 << 16) | (110 << 8) | 163: (208, 94, 176),
    (192 << 16) | (77 << 8) | 134: (190, 70, 150),
    (174 << 16) | (51 << 8) | 112: (170, 50, 130),    # dark purple
    (146 << 16) | (13 << 8) | 79: (170, 50, 130),
    # Snow colors
    (138 << 16) | (248 << 8) | 255: (150, 150, 150),  # dark grey
    (110 << 16) | (203 << 8) | 212: (180, 180, 180),  # light grey
    (82 << 16) | (159 << 8) | 170: (210, 210, 210),   # grey
    (40 << 16) | (93 << 8) | 106: (230, 230, 230),    # white
    (13 << 16) | (49 << 8) | 64: (230, 230, 230),
}

def convertPaletteToWXPro(filepath: str):
    # how was the old version slow as hell on a ryzen 5 7600x??
    img = PILImage.open(filepath).convert('RGB')
    data = np.array(img, dtype=np.uint32)
    packed = (data[:,:,0] << 16) | (data[:,:,1] << 8) | data[:,:,2]
    for old_packed, new_color in COLOR_MAP.items():
        mask = packed == old_packed
        data[mask] = new_color
    result = PILImage.fromarray(data[:,:,:3].astype(np.uint8))
    result.save(filepath, compression='tiff_lzw')

def getTime(timestamp) -> str:
    time:datetime = datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%m/%d/%Y %H:%M:%S")
        
    return str(time)

def makeRadarImages():
    boundaries = getImageBoundaries()
    CalculateBounds(boundaries.GetUpperRight(), boundaries.GetLowerLeft(),
                    boundaries.GetUpperLeft(), boundaries.GetLowerRight())
    times = getValidTimestamps(boundaries)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    coordinates = [(x, y) for y in range(yStart, yEnd + 1)
                   for x in range(xStart, xEnd + 1)]
    for ts in sorted(times):
        name = f"{ts}.{ts + boundaries.Expiration}.tif"
        final = os.path.join(OUTPUT_DIR, name)
        if os.path.isfile(final):
            try:
                with PILImage.open(final) as image:
                    if image.size != (boundaries.OGImgW, boundaries.OGImgH):
                        raise ValueError("Unexpected frame size")
                    image.load()
                continue
            except (OSError, ValueError):
                os.remove(final)
        tile_dir = os.path.join(".temp", "tiles", str(ts))
        temp = final + ".part.tif"
        try:
            with ThreadPoolExecutor(max_workers=min(12, len(coordinates))) as pool:
                futures = [pool.submit(downloadRadarTile,
                    f"https://api.weather.com/v3/TileServer/tile?product=twcRadarMosaic&ts={ts}&xyz={x}:{y}:6&apiKey={api_key}",
                    tile_dir, f"{ts}_{x}_{y}.png") for x, y in coordinates]
                for future in as_completed(futures):
                    future.result()
            with PILImage.new("RGB", (imgW, imgH)) as image:
                for x, y in coordinates:
                    with PILImage.open(os.path.join(tile_dir, f"{ts}_{x}_{y}.png")) as tile:
                        image.paste(tile.convert("RGB"), ((x - xStart) * 256, (y - yStart) * 256))
                # Preserve exact radar palette entries for the existing colour mapping.
                cropped = image.crop((upperLeftX, upperLeftY, lowerRightX, lowerRightY))
                resized = cropped.resize((boundaries.OGImgW, boundaries.OGImgH), PILImage.NEAREST)
                resized.save(temp, compression="tiff_lzw")
            convertPaletteToWXPro(temp)
            os.replace(temp, final)
            shutil.rmtree(tile_dir)
            l.info(f"Generated radar frame {name}")
        except Exception as exc:
            # Request exception strings can contain the configured API key.
            l.error(f"Skipping incomplete frame {ts}: {str(exc).replace(str(api_key), '[redacted]')}")
        finally:
            if os.path.isfile(temp):
                os.remove(temp)
    # Only remove expired frames, not every frame absent from a transient inventory.
    now = int(epochTime.time())
    for name in os.listdir(OUTPUT_DIR):
        parts = name.split(".")
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit() and parts[2] == "tif":
            if int(parts[1]) <= now and os.path.isfile(os.path.join(OUTPUT_DIR, name)):
                os.remove(os.path.join(OUTPUT_DIR, name))

def makeLatestRadarImage():
    return makeRadarImages()

def gen_radarload_files():
    now = int(epochTime.time())
    frames = []
    for name in os.listdir(OUTPUT_DIR):
        parts = name.split(".")
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit() and parts[2] == "tif":
            if int(parts[0]) <= now < int(parts[1]) and os.path.isfile(os.path.join(OUTPUT_DIR, name)):
                frames.append(name)
    if not frames:
        raise RuntimeError("No current radar TIFFs available for deployment")
    os.makedirs("output", exist_ok=True)
    outpath = os.path.join("output", "radarload.py")
    with open(outpath + ".part", "w", encoding="ascii", newline="\n") as out:
        for name in sorted(frames):
            out.write("wxdata.setImageData('radar.us', '/twc/data/volatile/images/radar/us/%s')\n" % name)
    os.replace(outpath + ".part", outpath)
    l.info(f"Generated radarload.py with {len(frames)} current frames")

if __name__ == "__main__":
    makeRadarImages()
    gen_radarload_files()