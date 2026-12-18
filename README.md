# FrameDock

A local-first, chat-driven video editor powered by GPT-6.3 Astra. Upload a video, get suggested cuts and a transcript, refine the timeline with chat or manual controls, add titles and effects, and export an MP4.

## Run

```sh
cd outputs/framedock
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
OPENAI_API_KEY=your_key .venv/bin/uvicorn server:app --host 127.0.0.1 --port 8765
```

Open <http://127.0.0.1:8765>. You can also enter an API key in the app for this browser session. The key is sent to the FrameDock server and OpenAI, and is not stored by the app. Manual editing and MP4 export work without an API key.

Uploaded source videos and exports are stored in `data/` on the server. The user can delete the OpenAI copy with the cloud icon after analysis. For a public deployment, add authentication, per-user storage, background rendering, and usage limits. Free Render hosting has temporary storage, so projects disappear when the instance restarts or sleeps.

## What works

- Single source video; multiple noncontiguous clips, reorder, trim, add, and delete
- Astra video + audio analysis, suggestions, timestamped transcript, and iterative chat edits
- Editable transcript, title cards on clips, caption toggle, aspect ratios, and visual effects
- Source preview and real MP4 export with FFmpeg
- Undo for AI and manual plan changes; save/load a project JSON file
- Attach a source video from the chat composer

## Deploy for a launch

Push this folder as a GitHub repository, then create a free Render web service from the repository. Render detects `render.yaml` and provides a public `onrender.com` URL. The app uses bring-your-own-key for Astra unless you add an `OPENAI_API_KEY` environment variable on the service. Use the public URL as the Product Hunt website link.

Use short videos for the first version. Model-generated timestamps and transcripts should be reviewed before export.
