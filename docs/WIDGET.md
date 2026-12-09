# Embedding the Aura Assistant widget

The widget is a single JavaScript file served by your Aura API at `/static/widget/aura-widget.js`. It renders inside a Shadow DOM, so it does not inherit or break your site's CSS. It never contains API keys: it only calls your Aura server, which holds the keys.

## 1. Configure the server

On the Aura API server, allow the domains that will embed the widget:

```env
ALLOWED_ORIGINS=https://www.yourstore.com,https://yourstore.com
```

The widget's own pages (`/`, `/demo`) are same-origin and need no CORS entry. Requests from origins that are not listed are refused by the browser.

## 2. Add the script tag

```html
<script src="https://YOUR-AURA-API/static/widget/aura-widget.js"
        data-brand="Your Store"
        data-accent="#8b5e3c"
        data-welcome="Hi! Ask me about products, shipping or returns."
        defer></script>
```

### Options

| Attribute | Default | Description |
|---|---|---|
| `data-api-base` | origin of the script URL | Aura API base URL, if the script is hosted elsewhere |
| `data-brand` | `Aura Assistant` | Name in the header |
| `data-accent` | `#8b5e3c` | Accent color (hex or `rgb()`; other values are ignored) |
| `data-welcome` | built-in text | Welcome message |
| `data-position` | `right` | `left` or `right` launcher position |
| `data-mode` | `floating` | `inline` renders inside a page element |
| `data-target` | none | CSS selector of the container for inline mode |
| `data-open` | `false` | `true` starts expanded |
| `data-suggestions` | from server | Suggested questions separated by a vertical bar |

You can also set `window.AuraAssistantConfig = { brand: "...", accent: "...", suggestions: ["..."] }` before the script loads.

### JavaScript API

```js
AuraAssistant.open();   AuraAssistant.close();
AuraAssistant.toggle(); AuraAssistant.reset();   // new conversation
```

For example, a "Chat with us" button: `<button onclick="AuraAssistant.open()">Chat with us</button>`.

## Standard HTML website

Paste the script tag just before `</body>` on every page where the chat should appear (or in a shared footer include).

## WordPress

Use one of these:

1. **Theme footer:** Appearance → Theme File Editor → `footer.php`, paste the tag before `<?php wp_footer(); ?>`. A child theme keeps the change through theme updates.
2. **Code in `functions.php`** (child theme or a small plugin):

   ```php
   add_action('wp_footer', function () {
       echo '<script src="https://YOUR-AURA-API/static/widget/aura-widget.js" data-brand="Your Store" data-accent="#8b5e3c" defer></script>';
   });
   ```
3. **A header/footer snippet plugin**: paste the tag into its footer field.

Add your WordPress domain to `ALLOWED_ORIGINS`. If a security plugin sets a Content Security Policy, allow your Aura API domain in `script-src` and `connect-src`, and allow inline styles for the widget (`style-src 'unsafe-inline'`), because its styles live inside its Shadow DOM.

## Laravel

Add the tag to your main Blade layout, for example `resources/views/layouts/app.blade.php`, before `</body>`:

```blade
<script src="{{ config('services.aura.url') }}/static/widget/aura-widget.js"
        data-brand="{{ config('app.name') }}"
        data-accent="#8b5e3c"
        defer></script>
```

```php
// config/services.php
'aura' => ['url' => env('AURA_API_URL', 'https://YOUR-AURA-API')],
```

Only the public API URL goes into Laravel. The Groq key stays on the Aura server.

## What was tested

- The floating widget, inline mode, suggested questions, product cards, sources, retry, new conversation, hand-off form, Escape key and mobile layout were checked in headless Chromium with Playwright.
- A plain HTML page served from a different origin (`http://localhost:8081`) loaded the widget from the API on `http://localhost:8000`, sent a message and rendered the answer, with that origin listed in `ALLOWED_ORIGINS`.
- An attempted HTML/JavaScript injection in a message rendered as plain text: no `<img>` elements and no `javascript:` links were created.

WordPress and Laravel snippets follow the same single-tag pattern but were **not** tested on live WordPress or Laravel installs.

## Privacy notes

- The session ID is a random value in `localStorage` that expires after 55 minutes of inactivity. The visible chat history is kept in `sessionStorage` for the current tab only.
- Conversation text is not logged on the server unless `LOG_CONVERSATIONS=true`.
- The hand-off form only sends what the customer types, plus the conversation summary if they tick the box after previewing it.
