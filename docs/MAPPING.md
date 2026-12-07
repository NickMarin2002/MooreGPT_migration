# Mapping MooreGPT (Open WebUI) → Copilot Studio-tussenformaat

Bron van waarheid in code: [`mooregpt_converter/schema.py`](../mooregpt_converter/schema.py) en
[`mooregpt_converter/mapping.py`](../mooregpt_converter/mapping.py).

Prompt-exports (`prompts-export*.json`) worden als instructies naar hetzelfde Copilot Studio-
tussenformaat getransformeerd. Het bronveld `content` wordt geregistreerd als `transformed` naar
`instructions.md`. Functions-, tools- en skills-exports worden niet als agents behandeld; ze
verschijnen als uitgesloten componenten met een handmatige-reviewreden.

De alternatieve uitvoer `m365-declarative-agent` gebruikt dezelfde genormaliseerde inputcomponenten,
maar is een apart Teams/Microsoft 365 app-packageformaat. Zie de hoofd-README voor de beperkte
ondersteuning en de verschilpunten; dit is geen Copilot Studio-solution-export.

Statussen:

- `mapped`: 1-op-1 overgenomen.
- `transformed`: omgezet naar een andere vorm.
- `unsupported`: geen tegenhanger, niet overgenomen.
- `missing`: niet aanwezig in de bron.
- `requires_manual_review`: een mens moet beslissen.

Fase van handmatige acties:

- `pre_deployment`: blokkeert `ready`.
- `post_deployment`: blokkeert niet.

## Topniveau

| Bronveld | Doel | Status | Handmatige actie |
|---|---|---|---|
| `id` | `agent.json:source.agent_id`, rapport `source_agent_id` | mapped (verplicht; ontbreekt → ongeldige invoer, exit 2) | – |
| `name` | `agent.json:copilot.name` | mapped; leeg/afwezig → missing + error `missing_name` (blocked) | – |
| `user_id` | `agent.json:source.owner.id` | mapped | – |
| `user` | `agent.json:source.owner` (naam, id) | transformed: e-mail en rol worden **niet** gekopieerd | warning `missing_owner` als naam ontbreekt |
| `base_model_id` | `agent.json:compatibility.source_model` | transformed | post: model kiezen en antwoorden vergelijken |
| `params.system` | `instructions.md` (bytegetrouw) | mapped; leeg/afwezig → missing + error `missing_instructions` (blocked) | pre: inkorten boven limiet; pre: prompt-variabelen `{{…}}` herschrijven |
| `params.temperature`, `top_p`, `max_tokens`, `frequency_penalty`, `presence_penalty`, `repeat_penalty`, `stream_response`, `function_calling` | `agent.json:compatibility.model_parameters` | requires_manual_review | post: nagaan of gedrag ervan afhangt |
| `params.custom_params` | idem, **alleen sleutelnamen** | requires_manual_review | post |
| `access_grants` | `agent.json:source.sharing_principals` (aantallen per type) | leeg → mapped; anders requires_manual_review | post: opnieuw delen |
| `is_active` | `agent.json:source.is_active` | mapped | warning `inactive_agent` bij `false` |
| `created_at`, `updated_at` | ISO 8601 UTC | transformed | – |
| `write_access` | – | unsupported (recht van de exporterende gebruiker) | – |
| overige | – | unsupported + warning `unknown_field` (error in strict) | – |

## `meta`

| Bronveld | Doel | Status | Handmatige actie |
|---|---|---|---|
| `description` | `agent.json:copilot.description` | mapped; leeg → missing + warning | – |
| `suggestion_prompts[]` (`content`, `title[]`) | `conversation-starters.json` (`title` = delen samengevoegd) | transformed; lege `content` → unsupported + warning | pre: reduceren boven limiet |
| `knowledge[]` `type=file` | `knowledge.json` bron `file` (naam, content-type, grootte) | requires_manual_review | pre: bestand uploaden/koppelen |
| `knowledge[]` `type=collection` | `knowledge.json` bron `collection` met bestandenlijst | requires_manual_review | pre: collectie herbouwen (bijv. SharePoint-bibliotheek) |
| `knowledge[]` met `http(s)`-URL | bron `website` of `sharepoint` (`*.sharepoint.com`) | requires_manual_review | pre: als knowledge toevoegen, rechten controleren |
| `knowledge[]` onbekend type | bron `unknown` | requires_manual_review + `unknown_field` | pre |
| `toolIds[]` | `tools.json` kind `tool` | requires_manual_review → **C** | pre: connector / custom connector / agent flow |
| `actionIds[]` | `tools.json` kind `action` | requires_manual_review → **C** | pre |
| `skillIds[]` | `tools.json` kind `skill` | requires_manual_review → **C** | pre |
| `capabilities.web_search` | `recommended_settings.web_search` | transformed (aan) / mapped (uit) | – |
| `capabilities.file_upload` | `recommended_settings.file_uploads` | transformed / mapped | – |
| `capabilities.code_interpreter` | `recommended_settings.code_interpreter` | transformed / mapped | – |
| `capabilities.vision` | `tools.json` kind `capability` | requires_manual_review (aan) | post (pre bij beeldmodel) |
| `capabilities.image_generation` | idem | requires_manual_review (aan) | post (pre bij beeldmodel) |
| `capabilities.citations`, `status_updates`, `usage`, `file_context`, `builtin_tools` | – | unsupported (Open WebUI UI-gedrag) | – |
| `builtinTools.web_search` / `code_interpreter` / `image_generation` | als bij `capabilities` | idem | idem |
| `builtinTools.knowledge` | gedekt door `knowledge.json` | mapped | – |
| `builtinTools.time`, `memory`, `chats`, `notes`, `channels` | – | unsupported (aan) / mapped (uit) | – |
| `defaultFeatureIds[]` | `agent.json:compatibility.default_features` | transformed | – |
| `guidelines` | – (inhoud niet gekopieerd) | requires_manual_review; leeg → missing | pre: beoordelen en evt. in instructions opnemen |
| `tags[].name` | `agent.json:metadata.tags` | mapped | – |
| `profile_image_url` | – | unsupported | post: icoon uploaden als het afwijkt van `/static/favicon.png` |
| `app_link`, `app_link_use_proxy`, `pin_by_default`, `hidden`, `tts` | – | unsupported (UI) | – |
| overige | – | unsupported + warning `unknown_field` (error in strict) | – |

## Nooit gekopieerd

De volgende gegevens worden bewust nooit naar de output gekopieerd:
- `knowledge[].file.data` (geëxtraheerde inhoud);
- `knowledge[].file.path` (serverpad);
- `knowledge[].user` (e-mail);
- `access_control`- en `access_grants`-principal-ID's;
- `user.email` en `user.role`;
- waarden van `custom_params`.
