```
Initiative:   INIT-2026-0038 · MiniMoi product · Pillar 1
Serves:       HANDOFF_CODEX_TO_CLAUDE_CODE_PARTNER_VOICE_AND_MEIN_DEUTSCH_v1.1_2026-12-30.md (v1.1), the partner voice points
Purpose:      The owner chooses, for each partner, which named voice speaks and how it is delivered, from the menu on the page, without touching the partner's persona, chat model or provider
Departs:      From "the voice card alone names the voice": the card is now the default under the owner's own choice
Supersedes:   None
Status:       built, tested on stand-ins only, not run against a provider or on a phone, not listened to · Claude Code · 30 December 2026
```

# Partner voices: a named voice and a delivery for calls

**Intent.** The menu had one Voice choice, OpenAI or Grok, and the reviewed voice card fixed the rest. This has worked when
the owner picks a voice and a delivery for Master Craftsman or Chief of Staff, the next call uses them, the partner names
the right voice when asked, the menu says what the last call was started with, and nothing else has changed.

## For the owner

In the ⋯ menu, under **Voice** (OpenAI or Grok):

- **Voice name.** The first option is "Card default", with the voice the reviewed card names. A voice that cannot be chosen
  is listed with the reason.
- **Delivery.** How it is spoken. The first option is "As the voice card says".

Both apply **from the next call**. During a call they are locked, as Voice is. A call that starts says "Speaking as Sage."
The line "Last call" at the foot of the menu says what the last call was started with.

| A voice name or a delivery | |
| --- | --- |
| Changes | the sound asked of the provider, and the name the partner gives for its own voice |
| Never changes | the chat model of any conversation, the partner's default model, the provider, the persona, the voice card, the other partner |

Each provider keeps its own name. Choosing Sage for OpenAI does nothing on Grok, and Sage is still there on return.

## The voices

"Feminine" or "masculine" is shown only where this repository records it. For the others the menu says that it is not
recorded. Nothing is guessed from a name.

| Provider | Voice | Presentation | Where it is recorded |
| --- | --- | --- | --- |
| OpenAI | Marin (Master Craftsman's card) | feminine | the owner's ear, 29 October 2026, Spec 165 §7 |
| OpenAI | Ballad (Chief of Staff's card) | masculine | the same |
| OpenAI | Cedar | masculine | given to the men among the practice personas, `domains/german/html_server.py` |
| OpenAI | Shimmer | feminine | a code comment on the older speech service, same file; weaker |
| OpenAI | Echo | masculine | the same comment; weaker |
| OpenAI | Alloy, Ash, Coral, Sage, Verse | not recorded | |
| Grok | Ara (Chief of Staff's card) | feminine | the owner's ear, 29 October 2026, Spec 165 §7 |
| Grok | Leo (Master Craftsman's card) | masculine | the same |
| Grok | Rex | masculine | given to the men among the practice personas |
| Grok | Eve, Sal | not recorded | |

Once the owner has listened to one, its row goes into `PRESENTATION` in `core/realtime_voice/partner_voices.py`.

**The two partners sound different.** A partner cannot be given the voice of the other partner's card on the same provider;
the menu and the server both say why. Not prevented: the owner choosing the same third voice for both. Each partner's
settings are in its own container, which cannot read the other's, so a check would be a guess.

## The deliveries

One fixed sentence is added after the card's text. The page sends the id, never words.

| Id | In the menu | Sentence |
| --- | --- | --- |
| `card` | As the voice card says | none |
| `slower` | Slower | Speak a little more slowly than usual, with short pauses. |
| `brisk` | Brisker | Speak a little more briskly than usual, and keep every word clear. |
| `softer` | Softer | Speak a little more softly than usual, and keep every word clear. |
| `plainer` | Plainer | Keep your tone of voice even and matter-of-fact. |
| `accent-british` | British accent (requested, not guaranteed) | When you speak English, use a British accent; when to speak which language stays as set above. |
| `accent-american` | American accent (requested, not guaranteed) | When you speak English, use an American accent instead of any English accent named above; when to speak which language stays as set above. |
| `accent-austrian-german` | Austrian accent in German (requested, not guaranteed) | When you speak German, use a natural Austrian accent, never exaggerated; when to speak which language stays as set above. |

One delivery applies to a partner on both providers. The card still decides which language is spoken.

## How it works

**Storage.** The same file and lock as Voice and the default model (`core/partner_settings.py`), one per owner and partner:
`voice_names` (`{"openai": …, "xai": …}`), `delivery` and their own `voice_revision`. A save of one choice keeps the others.
A file without these fields means the card's defaults.

**One effective choice.** `partner_voices.with_choice(card, setting, partner)` returns the card as a call uses it. The voice
asked of the provider, the partner's own words about its voice, the check that a provider has a voice at all, and the menu
all read it. The check made when a service starts knows no owner and uses the card alone.

| Situation | What happens |
| --- | --- |
| A saved name or delivery is no longer offered | the card's is used, the call goes on, the menu says so |
| The settings cannot be read at a call's start | the card's voice on the provider the page shows; the page says so |
| The page shows an older name or delivery than the saved one | the start is refused before anything is minted or paid for; the menu reads the saved choice again; the owner presses again |

**Saving.** `POST …/partner-settings`, the address the menu already uses, with
`{"voice_name": id or null, "provider": …, "delivery": id or null, "voice_revision": n, "idempotency_key": …}`; the name,
the delivery, or both. This never works out a chat model. A body that names `voice` is a provider change, as before.

| Answer | Meaning |
| --- | --- |
| 200 `voice_choice_saved` | saved, with the whole menu |
| 409 `voice_choice_changed` | changed on another device; the menu reads again |
| 409 `voice_name_unknown`, `voice_name_reserved`, `delivery_unknown` | not offered, with the reason |
| 422 (Master Craftsman), 400 (Chief of Staff) | wrong shape |

**The stale page.** The page sends the `voice_revision` its menu shows when a call starts. Another saved revision is refused
as `voice_changed`, the refusal a stale provider already had. A page loaded before this change sends none and gets the saved
choice. When Master Craftsman's walk reconnects by itself it sends none, so a change made meanwhile does not end the walk.

**The last call.** `<partner>-last-call.json` beside the settings: provider, model asked for, model served, voice, delivery
and time; no words of the call. When the provider does not name the model it serves, the menu says it is not recorded.

**Which calls follow the choice.**

| Path | Follows it |
| --- | --- |
| Direct calls, both partners | yes |
| Master Craftsman's walk | yes, with OpenAI's names, its only provider; the menu shows those |
| Relayed calls (transcribed, then read aloud) and managed calls | no; they keep Cedar, and the menu says these do not change them |

The managed path is off in every compose file unless a host turns it on, and its installer is pinned by a test.

## Limits

- An accent is a request. The provider may ignore it, or drift during a call.
- A name on the list was valid when the list was written. It has not been checked against either provider's current list.
  If a provider refuses one, the call does not start; choosing "Card default" goes back.
- Male or female is not recorded for seven of the fifteen voices.
- There is no choice of language here. The card decides it.
- "Last call" is what the server started, not proof of what was heard.

## Listening on staging

Needs the owner's word for paid calls. For each partner, then each provider:

1. Leave both on the default and start a call. Expect "Speaking as" with the card's voice. Ask "Which voice are you using?"
2. End. Choose a voice marked not recorded. Start, ask the same question, and listen: is it the named voice, and is it
   feminine, masculine or neutral? Write the answer down for the catalogue.
3. End. Try each delivery with the same two questions, one in English and one in German. For an accent, judge the first
   answer and the fifth.
4. Open the page in a second tab, change the voice there, and start in the first. Expect the refusal, then the new name in
   the menu, then a normal start.
5. Look at the Model line and at "Last call". The model must be as it was.
6. Put both back to the default.

## Going back

Set both to the first option in the menu; the next call is the card's own. To remove the feature, deploy the revision before
it: the older code ignores the new fields. A provider or default-model change made there keeps them.
