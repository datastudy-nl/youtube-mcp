"""MCP server that uploads videos to YouTube and sets up channels."""
import json
import logging
import os
import pickle
import sys
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Literal

import anyio
from anyio.to_thread import run_sync
from google.auth.exceptions import RefreshError, TransportError
from google_auth_oauthlib.flow import InstalledAppFlow, WSGITimeoutError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload
from httplib2 import HttpLib2Error
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AwareDatetime

HOME = Path.home() / ".youtube-mcp"
CLIENT_SECRET = Path(os.environ.get("YOUTUBE_CLIENT_SECRET") or HOME / "client_secret.json")
TOKENS = HOME / "tokens"
SCOPES = ["https://www.googleapis.com/auth/youtube"]
APPROVAL_SECONDS = 15 * 60
logging.getLogger("google_auth_oauthlib").setLevel(logging.WARNING)  # it would log the login code

server = MCPServer("youtube", instructions=(
    "Uploads and schedules videos on YouTube and sets up channels. Each upload and each change opens a window on the "
    "user's computer, and nothing is sent until they click the button there. Tell the user the window is open. "
    "If they say no, stop and ask what they want to change. Never retry on your own."))


def service(channel):
    """The YouTube API for one saved login. The name is looked up in the list, so it can never be a path."""
    saved = {p.stem: p for p in TOKENS.glob("*.pickle")}
    name = channel.lstrip("@").lower() if channel else next(iter(saved)) if len(saved) == 1 else None
    if name not in saved:
        raise ToolError(f"Pick a channel. Logged in: {', '.join('@' + s for s in saved) or 'none, use login first'}.")
    return build("youtube", "v3", credentials=pickle.loads(saved[name].read_bytes()), cache_discovery=False)


def fetch(youtube):
    items = youtube.channels().list(part="snippet,brandingSettings,status,statistics", mine=True).execute().get("items")
    if not items:
        raise ToolError("This Google account has no YouTube channel yet. Create one on youtube.com first.")
    return items[0]


def summary(channel):
    own = channel["brandingSettings"].get("channel", {})
    return {
        "channel": channel["snippet"].get("customUrl", channel["id"]),
        "name": channel["snippet"]["title"],
        "url": f"https://www.youtube.com/channel/{channel['id']}",
        "description": own.get("description", ""),
        "keywords": own.get("keywords", ""),
        "country": own.get("country", ""),
        "language": own.get("defaultLanguage", ""),
        "trailer": own.get("unsubscribedTrailer", ""),
        "made_for_kids": channel["status"].get("selfDeclaredMadeForKids"),
        "has_banner": "bannerExternalUrl" in channel["brandingSettings"].get("image", {}),
        "videos": channel["statistics"].get("videoCount"),
        "subscribers": channel["statistics"].get("subscriberCount"),
    }


async def google(call, *args, **kwargs):
    """Run a blocking Google call in a thread and turn its errors into something the model can act on."""
    try:
        return await run_sync(partial(call, *args, **kwargs))
    except HttpError as error:
        raise ToolError(f"YouTube refused this ({error.status_code}): {error.reason}") from error
    except RefreshError as error:
        raise ToolError("The saved login no longer works. Use login again for this channel.") from error
    except (OSError, HttpLib2Error, TransportError) as error:
        raise ToolError(f"No connection with YouTube: {error}") from error


async def approve(channel, action, fields, file=None):
    """Only a click in the window approves. A closed window, a crash or a timeout all count as no."""
    ask = {"channel": f"{channel['name']} ({channel['channel']})", "action": action, "fields": fields, "file": file}
    with anyio.move_on_after(APPROVAL_SECONDS):
        window = await anyio.run_process([sys.executable, str(Path(__file__).with_name("window.py"))],
                                         input=json.dumps(ask).encode(), check=False)
        if window.stdout.strip() == b"yes":
            return
    raise ToolError("The user did not approve this, so nothing was sent to YouTube. Ask them what they want.")


def existing(path):
    if not Path(path).is_file():
        raise ToolError(f"File not found: {path}")
    return str(Path(path).resolve())


def save(credentials):
    channel = summary(fetch(build("youtube", "v3", credentials=credentials, cache_discovery=False)))
    TOKENS.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = TOKENS / f"{channel['channel'].lstrip('@').lower()}.pickle"
    with open(path, "wb", opener=partial(os.open, mode=0o600)) as file:
        pickle.dump(credentials, file)
    return channel


@server.tool()
async def login() -> dict:
    """Log in to a YouTube channel. Opens the browser, where the user signs in and picks the channel.

    The login is saved, so this is needed once per channel.
    """
    if not CLIENT_SECRET.is_file():
        raise ToolError(f"No Google OAuth client at {CLIENT_SECRET}. The README explains how to get one.")
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
    try:
        # stdout belongs to the MCP protocol, so the library must not print its message there
        credentials = await run_sync(partial(flow.run_local_server, port=0, timeout_seconds=300,
                                             authorization_prompt_message=None, prompt="select_account consent"),
                                     abandon_on_cancel=True)
    except WSGITimeoutError as error:
        raise ToolError("Nobody finished the login in the browser within 5 minutes.") from error
    except Exception as error:  # the browser sends a refusal back as one of many oauthlib errors
        raise ToolError(f"The login did not succeed: {error}") from error
    return await google(save, credentials)


@server.tool()
async def channels() -> list[dict]:
    """List the channels that are logged in, with their current settings."""
    found = []
    for path in sorted(TOKENS.glob("*.pickle")):
        try:
            found.append(summary(await google(lambda: fetch(service(path.stem)))))
        except ToolError as error:
            found.append({"channel": "@" + path.stem, "error": str(error)})
    return found


@server.tool()
async def update_channel(
    channel: str | None = None,
    description: str | None = None,
    keywords: list[str] | None = None,
    country: str | None = None,
    language: str | None = None,
    trailer: str | None = None,
    made_for_kids: bool | None = None,
    banner: str | None = None,
    watermark: str | None = None,
) -> dict:
    """Change the settings of a channel, after the user approves it in a window. What you leave out stays as it is.

    The name, handle, profile picture and links can only be changed by the user in YouTube Studio.

    Args:
        channel: Handle, such as @name. Only needed when more than one channel is logged in.
        description: At most 1,000 characters.
        keywords: At most 500 characters together.
        country: Two letters, such as NL.
        language: Language of the name and description, such as en.
        trailer: Video ID that people who are not subscribed see on the channel page.
        made_for_kids: Whether the whole channel is made for kids.
        banner: Path of a 16:9 JPG or PNG, at least 2048x1152, at most 6 MB.
        watermark: Path of a square JPG or PNG, 150 to 1920 pixels, at most 1 MB. Shown during all videos.
    """
    banner, watermark = banner and existing(banner), watermark and existing(watermark)
    youtube = await google(service, channel)
    current = await google(fetch, youtube)
    before = summary(current)
    if keywords is not None:
        keywords = " ".join(f'"{word}"' if " " in word else word for word in keywords)
    settings = {"description": description, "keywords": keywords, "country": country, "language": language,
                "trailer": trailer, "made_for_kids": made_for_kids}
    changes = {name: value for name, value in settings.items() if value is not None and value != before[name]}
    fields = {name: f"{value}\n\nNow: {before[name] or 'empty'}" for name, value in changes.items()}
    fields |= {name: path for name, path in {"banner": banner, "watermark": watermark}.items() if path}
    if not fields:
        return before
    await approve(before, "Change channel", fields)

    steps = {}
    names = {"language": "defaultLanguage", "trailer": "unsubscribedTrailer"}
    branding = {names.get(name, name): value for name, value in changes.items() if name != "made_for_kids"}
    if branding:
        # YouTube clears every setting that is missing here, so send the current ones along
        body = {"id": current["id"], "brandingSettings": {"channel": current["brandingSettings"].get("channel", {}) | branding}}
        steps["settings"] = youtube.channels().update(part="brandingSettings", body=body)
    if "made_for_kids" in changes:
        steps["made_for_kids"] = youtube.channels().update(
            part="status", body={"id": current["id"], "status": {"selfDeclaredMadeForKids": made_for_kids}})
    if banner:
        steps["banner"] = youtube.channelBanners().insert(media_body=MediaFileUpload(banner))
    if watermark:
        steps["watermark"] = youtube.watermarks().set(
            channelId=current["id"], media_body=MediaFileUpload(watermark),
            body={"timing": {"type": "offsetFromStart", "offsetMs": "0"}})
    done = []
    for name, request in steps.items():
        try:
            await google(request.execute)
        except ToolError as error:
            raise ToolError(f"Changed: {', '.join(done) or 'nothing'}. Stopped at {name}. {error}") from error
        done.append(name)
    return summary(await google(fetch, youtube))


@server.tool()
async def upload_video(
    ctx: Context,
    file: str,
    title: str,
    description: str,
    visibility: Literal["public", "unlisted", "private"],
    made_for_kids: bool,
    ai_content: bool,
    tags: list[str] | None = None,
    category: str = "22",
    language: str | None = None,
    publish_at: AwareDatetime | None = None,
    paid_promotion: bool = False,
    notify_subscribers: bool = True,
    thumbnail: str | None = None,
    channel: str | None = None,
) -> dict:
    """Upload one video, after the user approves it in a window that shows everything below.

    Args:
        file: Path of the video. YouTube makes it a Short by itself when it is vertical or square and at most 3 minutes.
        title: At most 100 characters, without < and >.
        description: At most 5,000 characters, without < and >.
        visibility: Who can see it. Ask the user if they did not say.
        made_for_kids: Whether it is made for children. This is a legal statement by the user.
        ai_content: Whether it has realistic altered or AI-made content that viewers could take for real.
        tags: At most 500 characters together.
        category: 1 film, 2 cars, 10 music, 15 animals, 17 sports, 19 travel, 20 gaming, 22 people, 23 comedy,
            24 entertainment, 25 news, 26 how-to, 27 education, 28 science and technology.
        language: Language of the title, description and speech, such as en.
        publish_at: Makes the video public at this time, such as 2027-01-31T18:00:00+01:00. Private until then.
        paid_promotion: Whether somebody paid for this video or for something in it.
        notify_subscribers: Whether subscribers get a notification.
        thumbnail: Path of a JPG or PNG. Not for Shorts, which only take one after YouTube has processed them.
        channel: Handle, such as @name. Only needed when more than one channel is logged in.
    """
    file, thumbnail = existing(file), thumbnail and existing(thumbnail)
    size = os.stat(file)
    youtube = await google(service, channel)
    target = summary(await google(fetch, youtube))
    await approve(target, "Upload video", {
        "title": title,
        "visibility": f"private, then public at {publish_at:%d %B %Y %H:%M %z}" if publish_at else visibility,
        "made for kids": made_for_kids,
        "realistic AI content": ai_content,
        "paid promotion": paid_promotion,
        "notify subscribers": notify_subscribers,
        "category": category,
        "language": language or "not set",
        "file": f"{file} ({size.st_size / 1e6:.1f} MB)",
        "thumbnail": thumbnail or "chosen by YouTube",
        "description": description,
        "tags": ", ".join(tags or []),
    }, file)
    now = os.stat(file)
    if (now.st_size, now.st_mtime_ns) != (size.st_size, size.st_mtime_ns):
        raise ToolError("The file changed after the window opened, so it was not uploaded.")

    snippet = {"title": title, "description": description, "tags": tags or [], "categoryId": category}
    if language:
        snippet |= {"defaultLanguage": language, "defaultAudioLanguage": language}
    status = {"privacyStatus": "private" if publish_at else visibility, "selfDeclaredMadeForKids": made_for_kids,
              "containsSyntheticMedia": ai_content}
    if publish_at:
        status["publishAt"] = publish_at.isoformat()
    request = youtube.videos().insert(
        part="snippet,status,paidProductPlacementDetails", notifySubscribers=notify_subscribers,
        media_body=MediaFileUpload(file, chunksize=8 * 1024 * 1024, resumable=True),
        body={"snippet": snippet, "status": status,
              "paidProductPlacementDetails": {"hasPaidProductPlacement": paid_promotion}})
    video = None
    while video is None:
        try:
            progress, video = await google(request.next_chunk, num_retries=5)
        except ToolError as error:
            raise ToolError(f"{error} If the upload had already started, look in YouTube Studio before trying again, "
                            "or the video may appear twice.") from error
        if progress:
            await ctx.report_progress(progress.progress(), 1, "Uploading")

    result = {"id": video["id"], "url": f"https://youtu.be/{video['id']}", "channel": target["channel"],
              "visibility": video["status"]["privacyStatus"], "publish_at": video["status"].get("publishAt")}
    if thumbnail:
        try:
            await google(youtube.thumbnails().set(videoId=video["id"], media_body=MediaFileUpload(thumbnail)).execute)
            result["thumbnail"] = "set"
        except ToolError as error:
            result["thumbnail"] = f"The video is uploaded, but the thumbnail failed. {error}"
    return result


@server.tool()
async def schedule_videos(times: dict[str, AwareDatetime], ai_content: bool, channel: str | None = None) -> dict:
    """Make private videos that are already on YouTube public at a set time, after the user approves the list in a window.

    Also moves a time that was set before. Only for videos that were never public. New videos can get a time in upload_video.

    Args:
        times: For every video ID the time it becomes public, such as 2027-01-31T18:00:00+01:00.
        ai_content: Whether these videos have realistic altered or AI-made content that viewers could take for real.
            YouTube does not tell what was chosen at the upload, and forgets it when it is not sent again.
        channel: Handle, such as @name. Only needed when more than one channel is logged in.
    """
    youtube = await google(service, channel)
    target = summary(await google(fetch, youtube))
    found = await google(youtube.videos().list(part="snippet,status", id=",".join(times), maxResults=50).execute)
    videos = {video["id"]: video for video in found["items"]}
    for name, time in times.items():
        if name not in videos:
            raise ToolError(f"There is no video {name} on this channel.")
        if videos[name]["status"]["privacyStatus"] != "private":
            raise ToolError(f"Video {name} is {videos[name]['status']['privacyStatus']}. Only private videos can be scheduled.")
        if time <= datetime.now(timezone.utc):
            raise ToolError(f"The time for {name} is in the past, which would make it public at once.")
    order = sorted(times, key=times.get)
    await approve(target, "Schedule videos", {
        f"{i}. {videos[name]['snippet']['title']}": f"public at {times[name]:%A %d %B %Y %H:%M %z}, https://youtu.be/{name}"
        for i, name in enumerate(order, 1)} | {"realistic AI content": ai_content})

    done = {}
    for name in order:
        # YouTube clears every setting that is missing here, so send the current ones along
        keep = {key: value for key, value in videos[name]["status"].items()
                if key in ("privacyStatus", "embeddable", "license", "publicStatsViewable", "selfDeclaredMadeForKids")}
        status = keep | {"publishAt": times[name].isoformat(), "containsSyntheticMedia": ai_content}
        try:
            video = await google(youtube.videos().update(part="status", body={"id": name, "status": status}).execute)
        except ToolError as error:
            raise ToolError(f"Scheduled: {', '.join(done) or 'nothing'}. Stopped at {name}. {error}") from error
        done[name] = video["status"].get("publishAt")
    return done


def main():
    server.run()


if __name__ == "__main__":
    main()
