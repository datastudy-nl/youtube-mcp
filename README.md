# youtube-mcp

Let your AI upload videos to YouTube and set up your channel, while you approve every change yourself.

Before anything is sent, a window opens on your computer with the channel, the title, the description and everything else that will be published. You can play the video from there. Nothing happens until you click the button. Closing the window, or 15 minutes without a click, counts as no.

## Tools

| Tool | What it does | Asks you first |
|---|---|---|
| `login` | Opens Google in your browser, where you sign in and pick a channel. Once per channel. | You sign in yourself |
| `channels` | Lists the channels you logged in to, with their settings. | No, it only reads |
| `upload_video` | Uploads a video with title, description, tags, category, language, visibility, planned time, thumbnail, and the made for kids, AI content and paid promotion statements. | Yes, for every video |
| `schedule_videos` | Gives private videos that are already on YouTube the time they become public, or moves that time. | Yes, one list for all of them |
| `update_channel` | Changes the description, keywords, country, language, trailer, made for kids setting, banner and watermark. What you don't mention stays the same. | Yes, for every change |

YouTube has no API for the channel name, handle, profile picture and links. Change those in [YouTube Studio](https://studio.youtube.com).

## Install

You need Python 3.11 or newer with Tk (on Debian and Ubuntu: `sudo apt install python3-tk`) and [uv](https://docs.astral.sh/uv/).

### 1. Get a Google OAuth client

1. Create a project in the [Google Cloud console](https://console.cloud.google.com) and turn on the **YouTube Data API v3**.
2. Fill in the OAuth consent screen, then set its publishing status to **In production**. In "Testing", Google ends your login after 7 days.
3. Create an OAuth client of the type **Desktop app** and download the JSON file.
4. Save it as `.youtube-mcp/client_secret.json` in your home folder, or put its path in `YOUTUBE_CLIENT_SECRET`.

Google warns that the app is not verified when you log in. That is your own project, so you can continue.

### 2. Add the server

Claude Code:

```
claude mcp add --scope user youtube -- uvx --from git+https://github.com/datastudy-nl/youtube-mcp youtube-mcp
```

Other apps that take a JSON block:

```json
{
  "mcpServers": {
    "youtube": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/datastudy-nl/youtube-mcp", "youtube-mcp"]
    }
  }
}
```

### 3. Use it

> Log in to my YouTube channel, then upload clip.mp4 as unlisted. Write a title and description for it.

## Good to know

- **Your login** is saved in `.youtube-mcp/tokens/` in your home folder, one pickle file per channel. Whoever has that file can manage your channel, so don't share it. Loading a pickle can run code, so never put somebody else's file there. You can end a login in your [Google account](https://myaccount.google.com/connections).
- **What the window protects:** an AI can't approve an upload through this server. An AI that may also run any command on your computer, or control your mouse, could go around the window. Keep those permissions tight.
- **The server must run on the computer you sit at**, because the window opens there.
- **Limits:** YouTube allows 100 uploads per day per Google project by default.

## Develop

```
git clone https://github.com/datastudy-nl/youtube-mcp
cd youtube-mcp
uv run python -m unittest discover -s tests
```

The tests use a fake YouTube, so they never upload anything. One of them opens the real window for a moment.

[MIT](LICENSE). Not made or endorsed by YouTube or Google.
