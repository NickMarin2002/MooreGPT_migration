# MooreGPT → Microsoft Copilot Studio: conversietool

`mooregpt_converter` zet geëxporteerde MooreGPT-agents om naar een gestandaardiseerd
tussenformaat. Dat formaat is de basis voor (handmatige of later geautomatiseerde) deployment
naar Microsoft Copilot Studio. Per agent legt de tool vast wat automatisch over kan, wat is
getransformeerd en wat handmatig moet worden beoordeeld. Niets wordt stilzwijgend weggelaten.

> De converter **deployt niets**. Deployment zit achter een aparte adapterlaag. Op dit moment
> zijn er alleen een `noop`- en een `file`-adapter (zie [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)).

Daarnaast is er een tweede pipeline: het **archiveren van álle agents**, ook inactieve agents en
agents die niet worden gemigreerd. Het resultaat is een herstelbaar archief met checksums dat
later naar één SharePoint-documentbibliotheek gaat. De commando's zijn `archive`,
`validate-archive`, `prepare-migration` en `sharepoint-upload --dry-run`. Zie
[docs/ARCHIVE.md](docs/ARCHIVE.md) en [docs/SHAREPOINT.md](docs/SHAREPOINT.md).

## Inhoud

- [Architectuur](#architectuur)
- [Installatie](#installatie)
- [Gebruik (CLI)](#gebruik-cli)
- [Verwacht MooreGPT-exportformaat](#verwacht-mooregpt-exportformaat)
- [Output](#output)
- [Mapping naar Copilot Studio](#mapping-naar-copilot-studio)
- [Complexiteit, readiness en exitcodes](#complexiteit-readiness-en-exitcodes)
- [Dry-run en strict mode](#dry-run-en-strict-mode)
- [Selectie van agents en het Excel-masterbestand](#selectie-van-agents-en-het-excel-masterbestand)
- [Omgang met unsupported velden](#omgang-met-unsupported-velden)
- [Security](#security)
- [Bekende beperkingen](#bekende-beperkingen)
- [Tests en kwaliteitscontroles](#tests-en-kwaliteitscontroles)
- [Planning deployment-adapter](#planning-deployment-adapter)

## Architectuur

Alleen de Python-standaardbibliotheek, geen runtime-dependencies. Elke stap zit in een eigen module:

```
parsing.py        bestanden zoeken, groottelimiet, content-sniffing, JSON inlezen (read-only)
validation.py     structuur- en typecontrole per agentrecord
mapping.py        veld-voor-veld mapping naar ConvertedAgent + status per veld
schema.py         inventaris van bekende MooreGPT-velden en de mappingregels
classification.py complexiteit (A/B/C), deployment readiness, volgende stap
usage.py          optionele usage-gegevens (CSV-export masterbestand) en selectie
reporting.py      agent.json, knowledge.json, tools.json, rapporten, samenvatting
writer.py         slugs, path-traversal-controle, --force-bescherming, deterministische output
pipeline.py       orkestratie: parse → validate → map → select → classify → write
cli.py            command-line interface (convert, deploy, archive, validate-archive, prepare-migration, sharepoint-upload)
deploy/           adapterinterface + noop- en file-adapter (los van de converter)
archive.py        archief van alle agents: originelen, varianten, normalized output, metadata, manifest
checksums.py      SHA-256 en checksum.json
archive_validate.py  controle achteraf (checksums, tellingen) en teruglezen voor prepare-migration
sharepoint.py     uploadplan voor één documentbibliotheek (alleen dry-run)
```

Datamodellen staan in `models.py` (dataclasses en enums). Omgevingsinstellingen staan in
`config.py` en worden gelezen uit environment variables (zie `.env.example`).

## Installatie

Vereist Python ≥ 3.11 (getest met 3.14) op Windows of Linux.

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate      Linux/macOS:  source .venv/bin/activate
pip install -r requirements-dev.txt   # alleen nodig voor tests/lint; de converter zelf heeft geen dependencies
```

Daarna is de tool vanuit de root van de repository te gebruiken met `python -m mooregpt_converter`.
Wil je het commando `mooregpt-converter` gebruiken, installeer dan met `pip install -e .`.

## Gebruik (CLI)

```bash
# Map met exports (alle *.json, niet-recursief), eerst als dry-run
python -m mooregpt_converter convert --input ./exports --output ./converted --dry-run

# Echte conversie
python -m mooregpt_converter convert --input ./exports --output ./converted

# Eén bestand
python -m mooregpt_converter convert --input ./exports/models-export.json --output ./converted

# Het synthetische voorbeeld uit deze repo
python -m mooregpt_converter convert --input examples/exports/example-agents.json --output ./converted
```

| Optie | Betekenis |
|---|---|
| `--input` | Exportbestand of map met `*.json`-exports (verplicht) |
| `--output` | Outputmap (verplicht, moet verschillen van de input) |
| `--dry-run` | Volledige conversie en rapportage op het scherm, maar er wordt niets geschreven |
| `--force` | Bestaande output van **deze** agents en de samenvatting overschrijven |
| `--format` | `auto` (standaard) of `json`. Andere formaten worden bewust niet ondersteund (zie beperkingen) |
| `--strict` | Onbekende velden worden fouten; bij ongeldige invoer wordt niets geschreven |
| `--verbose` / `-v` | Debuglogging (zonder prompts of documentinhoud) |
| `--usage-file` | CSV-export van de tabel `AgentMigratieTabel` (usage en prioriteit) |
| `--agent-id ID` | Alleen deze agent(s), herhaalbaar |
| `--priority P1` | Alleen deze prioriteit(en), herhaalbaar. Vereist usage-gegevens |
| `--complexity C_INTEGRATIONS` | Alleen deze complexiteitsklasse(n), herhaalbaar |
| `--active-only` | Alleen agents die in de laatste 30 dagen zijn gebruikt. Vereist usage-gegevens |

Deployment-adapter (los van de conversie):

```bash
python -m mooregpt_converter deploy --input ./converted --adapter noop
python -m mooregpt_converter deploy --input ./converted --adapter file --target ./staging [--include-manual-review] [--dry-run] [--force]
```

## Verwacht MooreGPT-exportformaat

MooreGPT draait op Open WebUI. De tool verwerkt de **models export** van Open WebUI: een
JSON-array van modelobjecten. Eén los object wordt ook geaccepteerd. De veldinventaris is
afgeleid van de structuur (veldnamen en types) van echte MooreGPT-exports. Inhoud is daarbij
niet gebruikt en niet opgenomen.

```jsonc
[
  {
    "id": "…",                    // verplicht, unieke agent-ID
    "name": "…",                  // verplicht voor deployment
    "user_id": "…", "user": { "id": "…", "name": "…", "email": "…", "role": "…" },
    "base_model_id": "…",
    "params": { "system": "…", "temperature": 0.2, … },   // system = instructions (verplicht)
    "meta": {
      "description": "…",
      "capabilities": { "web_search": true, "file_upload": true, "vision": true, … },
      "builtinTools": { "web_search": true, "memory": true, … },
      "knowledge": [ { "type": "file", … }, { "type": "collection", "files": [ … ] } ],
      "suggestion_prompts": [ { "content": "…", "title": ["…", "…"] } ],
      "toolIds": ["…"], "actionIds": ["…"], "skillIds": ["…"],
      "defaultFeatureIds": ["…"], "guidelines": "…", "tags": [ { "name": "…" } ],
      "profile_image_url": "…", "app_link": "…", "pin_by_default": false, "hidden": false, "tts": { … }
    },
    "access_grants": [ { "principal_type": "group", "principal_id": "…", "permission": "read", … } ],
    "is_active": true, "created_at": 1700000000, "updated_at": 1700000000, "write_access": true
  }
]
```

Een volledig synthetisch voorbeeld staat in [examples/exports/example-agents.json](examples/exports/example-agents.json).
Komt dezelfde agent-ID in meerdere bestanden voor (bijvoorbeeld bij gepagineerde exports), dan
wint het record met de nieuwste `updated_at`. Dit wordt als warning `duplicate_source` gemeld.

## Output

```
converted/
  migration-summary.json          één record per agent + uitgesloten en ongeldige invoer
  migration-summary.csv           idem, puntkomma-gescheiden (UTF-8 met BOM) voor Excel
  <agent-slug>/
    agent.json                    naam, beschrijving, eigenaar, aanbevolen instellingen, compatibiliteit
    instructions.md               system prompt, byte-voor-byte gelijk aan de bron
    knowledge.json                manifest van kennisbronnen (géén bestandsinhoud)
    tools.json                    tools/actions/skills/features die een Copilot-tegenhanger nodig hebben
    conversation-starters.json    suggested prompts
    migration-report.json         veldstatussen, warnings, errors, handmatige acties, readiness
```

`<agent-slug>` = ASCII-versie van de naam + `-` + 8 tekens van de SHA-256 van de agent-ID,
bijvoorbeeld `notulen-assistent-voorbeeld-bcdcb9fd`. De slug is uniek, stabiel en veilig op
Windows en Linux. Volledige voorbeeldoutput staat in [examples/converted-example/](examples/converted-example/).

Fragment van een `migration-report.json` (C-agent):

```json
{
  "source_agent_id": "voorbeeld-weerbericht-tool",
  "complexity": "C_INTEGRATIONS",
  "deployment_readiness": "needs_manual_review",
  "requires_manual_review_fields": ["params.temperature", "meta.toolIds[0]", "meta.actionIds[0]"],
  "warnings": [{ "code": "prompt_variables", "message": "Instructions use Open WebUI prompt variables that Copilot Studio does not resolve: CURRENT_DATE.", "field": "params.system" }],
  "manual_actions": [
    { "field": "meta.toolIds[0]", "phase": "pre_deployment", "action": "Tool 'voorbeeld_weer_api': Rebuild as a Power Platform connector, custom connector or agent flow; …" }
  ],
  "recommended_next_step": "Complete 3 pre-deployment manual action(s) from migration-report.json, then deploy."
}
```

Elk rapport bevat ten minste `source_agent_id`, `source_agent_name`, `conversion_timestamp`,
`converter_version`, `mapped_fields`, `transformed_fields`, `unsupported_fields`,
`missing_required_fields`, `warnings`, `errors`, `manual_actions`, `deployment_readiness`,
`complexity` en `recommended_next_step`. Daarnaast bevat het `field_statuses` (status, doel en
toelichting per bronveld), `requires_manual_review_fields`, `missing_fields`,
`usage_filter_status` en `usage`.

## Mapping naar Copilot Studio

Kort overzicht. De volledige tabel per veld staat in [docs/MAPPING.md](docs/MAPPING.md).

| MooreGPT | Copilot Studio / output | Status |
|---|---|---|
| `name` | agentnaam (`agent.json`) | mapped (verplicht) |
| `meta.description` | beschrijving | mapped |
| `params.system` | instructions (`instructions.md`) | mapped (verplicht) |
| `meta.suggestion_prompts` | suggested prompts | transformed |
| `user` / `user_id` | eigenaar (naam + ID, geen e-mail) | transformed / mapped |
| `meta.knowledge` (file, collection) | knowledge-manifest | requires_manual_review |
| websites / SharePoint-URL's in knowledge | knowledge-manifest | requires_manual_review |
| `meta.toolIds`, `actionIds`, `skillIds` | connector/action-review (`tools.json`) | requires_manual_review |
| `meta.capabilities.web_search` / `file_upload` / `code_interpreter` | aanbevolen instellingen | transformed |
| `meta.capabilities.vision` / `image_generation` | capability-review | requires_manual_review |
| `base_model_id`, `params.temperature` enz. | compatibiliteitsreview | transformed / requires_manual_review |
| `access_grants` | opnieuw delen na deployment | requires_manual_review |
| `meta.guidelines` | samenvoegen met instructions? | requires_manual_review |
| UI-velden (`profile_image_url`, `app_link`, `pin_by_default`, `hidden`, `tts`, `write_access`) | — | unsupported |
| onbekende velden | — | unsupported + warning (error in strict mode) |

## Complexiteit, readiness en exitcodes

**Complexiteit**
- `A_SIMPLE`: instructions en eventueel starters.
- `B_KNOWLEDGE`: één of meer knowledge-bronnen.
- `C_INTEGRATIONS`: tools, actions of skills. Wint van B.

**deployment_readiness**
- `ready`: alleen als aan alle voorwaarden is voldaan:
  - naam en instructions zijn aanwezig;
  - er zijn geen errors;
  - verplichte velden zijn gemapt;
  - er staan geen handmatige acties open die *vóór* deployment moeten gebeuren.
- `needs_manual_review`: er staan pre-deployment-acties open, bijvoorbeeld knowledge uploaden, een tool herbouwen of prompt-variabelen herschrijven.
- `blocked`: er ontbreekt een naam of instructions, er zijn typefouten, of er zijn onbekende velden in strict mode.

Elke integratie (tool/action/skill) móét een pre-deployment-actie hebben. Een interne controle
zet de agent op `blocked` als dat ontbreekt, zodat niets stilzwijgend wordt genegeerd.
Post-deployment-acties blokkeren niet. Voorbeelden: opnieuw delen, het model kiezen, en
vision/beeldgeneratie controleren. Die laatste staan in Open WebUI standaard aan. Alleen bij
een beeldmodel als bronmodel worden ze een pre-deployment-actie.

| Exitcode | Betekenis |
|---|---|
| 0 | Alle agents geconverteerd en `ready` |
| 1 | Algemene fout (bijv. output bestaat al zonder `--force`, onverwachte fout) |
| 2 | Ongeldige invoer (pad bestaat niet, kapotte JSON, record zonder ID, ongeldige instelling) |
| 3 | Gedeeltelijk geslaagd: ten minste één agent heeft handmatige vervolgacties |
| 4 | Ten minste één agent is `blocked` |
| 5 | Archief onvolledig of beschadigd: telling klopt niet, schrijf- of checksumfout (alleen archiefcommando's, zie [docs/ARCHIVE.md](docs/ARCHIVE.md)) |

Bij meerdere agents geldt de ernstigste code (1 > 5 > 2 > 4 > 3 > 0). Zonder `--strict` worden
geldige bestanden ook verwerkt als een ander bestand ongeldig is. De ongeldige invoer staat dan
in `migration-summary.json`.

## Dry-run en strict mode

- **`--dry-run`** voert parsing, validatie, mapping en classificatie volledig uit en toont
  per agent de readiness en complexiteit. Er wordt niets geschreven en er wordt geen map
  aangemaakt. Bestaande output die met `--force` overschreven zou moeten worden, wordt gemeld.
  De exitcode is dezelfde als bij een echte run.
- **`--strict`**:
  - onbekende velden en onbekende knowledge-types worden *errors*, waardoor de agent `blocked` wordt;
  - is er één ongeldig invoerbestand of record, dan stopt de run met exitcode 2 en wordt er niets geschreven.

## Selectie van agents en het Excel-masterbestand

Usage-gegevens (laatst gebruikt, runs, prioriteit) staan **niet** in de MooreGPT-export. Ze
staan in het masterbestand `MooreGPT_Copilot_Migratie_Master 1.xlsx` (werkblad *Migratie
Master*, tabel *AgentMigratieTabel*). Dat werkboek staat niet in deze repository. Daarom:

- leest of wijzigt de tool het werkboek **niet** en maakt er geen aannames over formules of de locatie ervan;
- kun je de tabel als CSV opslaan en meegeven met `--usage-file`. Puntkomma, komma of tab, en
  UTF-8 of Windows-1252 worden automatisch herkend. De kopregel mag in de eerste 10 regels staan.
  Gebruikte kolommen:
  - `Agent ID` (verplicht);
  - `Actief laatste 30d?` (Ja/Nee);
  - `Dagen sinds gebruik`;
  - `Runs 30d`;
  - `Prioriteit` (P1/P2/P3, ook "P1 - Hoog");
  - `Laatst gebruikt`.
- Ontbreekt `Actief laatste 30d?`, dan wordt actief afgeleid uit `Dagen sinds gebruik ≤ 30` of `Runs 30d > 0`.
- Agents zonder usage-gegevens worden bij `--active-only`/`--priority` **wel** geconverteerd,
  met `usage_filter_status = unknown`. Zonder usage-filter is de status `not_applied`.
- `migration-summary.csv` gebruikt waar mogelijk dezelfde kolomnamen als de mastertabel, zodat
  je de resultaten eenvoudig kunt importeren of naast de tabel kunt leggen. Het gaat om:
  - `Agent ID`, `Agentnaam`, `Eigenaar`, `Prioriteit` en `Actief laatste 30d?`;
  - `Instructions beschikbaar?`, `Knowledge-bronnen` en `Tools / integraties`;
  - `Complexiteit`, `Migratiestatus`, `Blokkade / notities` en `Volgende actie`.

  Technische extra kolommen zijn Engelstalig. De waarden van `Complexiteit` en `Migratiestatus`
  zijn codes, bijvoorbeeld `A_SIMPLE` en `converted_manual_actions_required`. Stem eventueel af
  hoe die in de master moeten worden weergegeven.

Kolommen uit de master zonder bron in de export worden niet gevuld:
- `Copilot-agent / URL`;
- `Testcases totaal/geslaagd`, `Testscore`;
- `Eigenaarvalidatie`.

## Omgang met unsupported velden

- Elk bronveld krijgt een status: `mapped`, `transformed`, `unsupported`, `missing` of
  `requires_manual_review`. De status staat met doel en toelichting in `field_statuses`.
- Velden die de tool niet kent, krijgen status `unsupported` met de warning `unknown_field`.
  In strict mode wordt dat een error. De betekenis van ongedocumenteerde velden wordt nooit geraden.
- Unsupported UI-instellingen (zoals icoon of pinnen) leveren geen handmatige actie op,
  maar staan wel in `unsupported_fields`.
- Integraties, knowledge en andere functionaliteit die niet automatisch kan worden
  overgezet, levert altijd een `manual_actions`-regel op, met fase `pre_deployment` of `post_deployment`.

## Security

- **Invoer wordt nooit gewijzigd.** Bestanden worden alleen gelezen. Dit wordt getest met hashes.
- **Groottelimiet**: standaard 25 MiB per bestand (`MOOREGPT_MAX_INPUT_BYTES`). Echte exports
  zijn enkele MB's.
- **Content-validatie**: de extensie wordt niet vertrouwd. De inhoud moet geldige UTF-8 zijn en
  beginnen met `{` of `[`.
- **Path traversal**: outputnamen zijn slugs van `[a-z0-9-]` met een hash. Elk pad wordt
  gecontroleerd op een directe child van de outputmap. Een naam als `../../etc` of `CON` kan
  niet ontsnappen.
- **Geen ongewenst overschrijven**: bestaande output vereist `--force`. Ook dan worden alleen
  mappen vervangen die zelf converter-output zijn (herkenbaar aan `migration-report.json`).
- **Dataminimalisatie**: de volgende gegevens komen niet in de output:
  - e-mailadressen en rollen van eigenaren;
  - principal-ID's (alleen aantallen per type);
  - geëxtraheerde bestandsinhoud (`file.data`);
  - serverpaden van uploads;
  - waarden van `custom_params`.
- **Logging** noemt alleen agent-ID's, veldpaden en aantallen. Prompts en documentinhoud worden nooit gelogd.
- **CSV-injectie**: cellen die met `=`, `+`, `-` of `@` beginnen, krijgen in de CSV een `'`-prefix.
- **Geen secrets**: er staan geen tenant-ID's, environment-ID's, connection strings of
  credentials in de code. Instellingen lopen via environment variables (`.env.example`). De tool
  leest zelf geen `.env`-bestanden.
- **Geen echte data in git**: `.gitignore` sluit `/exports/`, `/converted/`, `/output/`, `/archive/`,
  `/staging/` en `*.xlsx` uit. Tests en voorbeelden gebruiken uitsluitend synthetische data.

## Bekende beperkingen

- **Alleen JSON.** De MooreGPT-export is JSON. CSV/Excel als agentbron sluit niet aan op de
  export en is daarom niet geïmplementeerd. CSV wordt alleen gebruikt voor optionele usage-gegevens.
- **Bestandsinhoud van knowledge zit niet in de export.** Bestanden moeten handmatig opnieuw
  worden geüpload of via SharePoint worden gekoppeld. `knowledge.json` is een manifest.
- **Tools/actions/skills** zijn Open WebUI-functies (Python). Er is geen automatische vertaling
  naar connectors of flows. Elke integratie vraagt een ontwerpbeslissing.
- **Limieten van Copilot Studio** zijn configureerbaar en niet hard gecodeerd:
  - instructions: standaard 8000 tekens. Deze waarde staat in de officiële Microsoft-documentatie
    (Copilot Studio "requirements-quotas");
  - conversation starters: standaard 6. Deze limiet is **niet geverifieerd**: hij staat niet in de
    Microsoft-documentatie die we hebben gevonden. Zie [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#limieten-van-copilot-studio).
- **Instellingsnamen** in `recommended_settings` (`web_search`, `file_uploads`,
  `code_interpreter`) zijn neutrale namen. Controleer hoe ze in de huidige Copilot Studio-UI heten.
- **Open WebUI prompt-variabelen** (`{{CURRENT_DATE}}` e.d.) worden gedetecteerd, niet automatisch herschreven.
- **Betekenis van `meta.guidelines`** is niet gedocumenteerd. De inhoud wordt niet automatisch
  overgenomen en vraagt handmatige review.
- **Timestamps**: epoch in seconden, milliseconden of nanoseconden wordt heuristisch herkend.

## Tests en kwaliteitscontroles

```bash
pip install -r requirements-dev.txt
python -m pytest                       # alle unit- en integratietests
python -m pytest --cov                 # met coverage
python -m ruff format --check .        # formatter
python -m ruff check .                 # linter
python -m mypy                         # typechecker (strict)
```

Dezelfde controles draaien in GitHub Actions (`.github/workflows/ci.yml`) op Ubuntu en Windows.

## Planning deployment-adapter

Zie [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md). Samengevat:
1. De noop- en file-adapter zijn beschikbaar. Er wordt niets automatisch naar Copilot Studio
   gestuurd.
2. Een echte adapter (bijvoorbeeld via de Power Platform CLI of de Dataverse API) wordt pas
   gebouwd als vaststaat welke stabiele, gedocumenteerde interface in de tenant beschikbaar is
   en welke rechten daarvoor nodig zijn.
3. Browserautomatisering wordt niet gebruikt.
4. Kandidaatroute: `pac copilot extract-template` / `pac copilot create` (nog niet gebouwd).
