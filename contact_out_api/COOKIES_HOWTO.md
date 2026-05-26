# How to get your ContactOut auth token

To use the extension-based API, you must paste your live `x-xsrf-token` request header from contactout.com.

## Steps

1. Open Chrome and visit `https://contactout.com` (make sure you are **logged in**).
2. Press `F12` to open DevTools.
3. Go to the **Network** tab.
4. Trigger any ContactOut extension API call.
5. Click a request to `https://contactout.com/api/...`, for example:
   - `/api/statistics/engage`
   - `/api/v5/profiles/reveal`
6. Copy the request header value:
   - `x-xsrf-token`
7. Create a file named `cookies.json` in this folder with this content:

```json
{
  "x-xsrf-token": "PASTE_VALUE_HERE"
}
```

## Notes

- This token expires. Refresh `cookies.json` if you get 401/419.
- Never commit `cookies.json` to git.
- If you still have `XSRF-TOKEN` and `contactout_session` cookies, the script still supports them.

## Alternative (Network tab)

If you'd rather copy from a real request:

1. DevTools → **Network** tab.
2. Trigger any contactout.com API call (click the extension, view a profile).
3. Right-click any request to `contactout.com/api/...` → **Copy** → **Copy as cURL (bash)**.
4. From that cURL, extract the `x-xsrf-token:` header value.
