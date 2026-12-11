# MooreGPT → Microsoft Copilot: conversietool

`mooregpt_converter` zet geëxporteerde MooreGPT-agents om naar een gestandaardiseerd
tussenformaat. Dat formaat is de basis voor (handmatige of later geautomatiseerde) deployment
naar Microsoft Copilot Studio. Dezelfde gedeelde inputlaag kan ook Microsoft 365 declarative-agent
app-pakketten maken. Kies het uitvoerformaat expliciet; die twee formaten zijn niet uitwisselbaar.
Per component legt de tool vast wat automatisch over kan en wat handmatig moet worden beoordeeld.

> De converter **deployt niets**. Deployment zit achter een aparte adapterlaag. Op dit moment
> zijn er alleen een `noop`- en een `file`-adapter voor Copilot Studio-handoffbestanden
> (zie [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)).

## Inhoud

- [Architectuur](#architectuur)
- [Installatie](#installatie)
- [Gebruik (CLI)](#gebruik-cli)
- [Verwacht MooreGPT-exportformaat](#verwacht-mooregpt-exportformaat)
- [Output](#output)
- [Runs, validatie en rapporten](#runs-validatie-en-rapporten)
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

De code staat in `mooregpt_converter/` en scheidt broninvoer, migratielogica en uitvoerformaten:

```
MooreGPT JSON
    │
    ▼
inputs/  ── MooreGPTExportParser, normalisatie en validatie
    │
    ▼
SourceRecord + SourceComponent  ── models.py
    │
    ▼
migration/  ── gedeelde mapping, selectie en conversiecoördinatie
    │
    ▼
ConvertedAgent  ── models.py
    │
    ▼
exporters/  ── Exporter-contract + registry, gekozen met --output-type
    ├── copilot_studio/          hand-offbestanden en migratierapporten
    └── m365_declarative_agent/  Microsoft 365 app-pakketten (ZIP)
    │
    ▼
runs/  ── run-config, runmap per run, externe validatie (bijv. wiqd) en rapporten

deployment/  ── losse stap ná conversie (noop- en file-adapter)
```

| Map | Inhoud |
|---|---|
| `mooregpt_converter/` | Alle Python-code (de tool zelf) |
| `config/` | Run-configs: `m365_test.json` (M365-pakketten + wiqd-validatie) en `copilot_studio_test.json` (Copilot Studio-handoff) |
| `data/` | Echte MooreGPT-exports (niet in git) |
| `output/` | Alleen gegenereerde runs, één map per run (niet in git) |

De modellen beschrijven de grenzen tussen de stappen:

- `SourceRecord` bewaart het oorspronkelijke JSON-object samen met bronbestand, positie en
  componenttype; zo blijft de herkomst beschikbaar.
- `SourceComponent` is de genormaliseerde, uitvoer-neutrale weergave: identiteit, naam,
  beschrijving, instructies, activiteit, afhankelijkheden en de verwijzing naar het bronrecord.
- `ConvertedAgent` is het gedeelde conversieaggregate voor de exporters. Het bevat de
  doelgerichte agentvelden, usage-metadata, veldstatussen, waarschuwingen/fouten, handmatige
  acties en afgeleide complexiteit/readiness.

Kleinere value objects in `models.py` leggen onder meer kennisbronnen, tools, veldstatussen en
validatie-issues vast. `MooreGPTExportParser` maakt `SourceRecord`- en `SourceComponent`-objecten;
elke exporter implementeert het `Exporter`-contract (`exporters/base.py`) en kan de gedeelde invoer- en
migratielogica hergebruiken. Een extra uitvoerformaat kan worden toegevoegd als handler en in de
registry worden geregistreerd. De deployment-adapters blijven een aparte stap na conversie.
Omgevingsinstellingen staan in `config.py` en komen uit environment variables (zie `.env.example`).

## Installatie

Vereist Python ≥ 3.11 (getest met 3.14) op Windows of Linux.

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate      Linux/macOS:  source .venv/bin/activate
python -m pip install -e .
python -m pip install -r requirements-dev.txt   # alleen nodig voor tests/lint
```

Na installatie is de tool vanuit elke map te gebruiken met `python -m mooregpt_converter` of
`mooregpt-converter`.

## Gebruik (CLI)

```bash
# Alles uit de config: input, naam, outputtype, selectie en validatie. Eerst als dry-run.
python -m mooregpt_converter convert --config config/m365_test.json --dry-run
python -m mooregpt_converter convert --config config/m365_test.json
python -m mooregpt_converter convert --config config/copilot_studio_test.json

# Zelfde config, andere naam voor de runmap (bijv. om een experiment te herkennen)
python -m mooregpt_converter convert --config config/m365_test.json --run-name limiet-10

# Validatie opnieuw draaien op een bestaande run (gebruikt de config.json-kopie in die run)
python -m mooregpt_converter validate --run output/20261207-143005_m365-test

# Zonder config: map met exports (alle *.json, niet-recursief)
python -m mooregpt_converter convert --input ./exports --output-type m365-declarative-agent

# In precies deze map schrijven, zonder runmap (bijv. voor scripts of de deploy-stap)
python -m mooregpt_converter convert --input examples/exports/example-agents.json --output ./converted
```

| Optie | Betekenis |
|---|---|
| `--config` | Run-config (zie [Runs, validatie en rapporten](#runs-validatie-en-rapporten)); `--selection-config` is een verouderde alias |
| `--input` | Exportbestand of map met `*.json`-exports (standaard `run.input` uit de config) |
| `--run-name` | Naam in de runmap (standaard `run.name` uit de config, anders het outputtype) |
| `--output-root` | Map waarin de runmappen komen (standaard `run.output_root`, anders `./output`) |
| `--output` | Schrijf in precies deze map in plaats van een nieuwe runmap (moet verschillen van de input) |
| `--no-validate` | De validatiestappen uit de config overslaan |
| `--output-type` | `copilot-studio` (standaard) of `m365-declarative-agent`; overschrijft `run.output_type` |
| `--m365-manifest-version` | Teams-manifestversie voor `m365-declarative-agent` (standaard `1.19`) |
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

MooreGPT draait op Open WebUI. De inputlaag leest JSON-arrays en losse objecten uit
`models-export*.json`, `prompts-export*.json`, `functions-export*.json`, `tools-export*.json`
en `skills-export*.json`. JSON-bestanden met andere namen blijven ondersteund als
model/agent-export voor achterwaartse compatibiliteit. Voor een map worden alle JSON-bestanden
niet-recursief verwerkt; meerdere bestanden per type zijn toegestaan.

De Copilot Studio-uitvoer converteert model- en promptrecords naar het bestaande tussenformaat.
Functions, tools en skills worden opgenomen als handmatige-reviewitems; hun code wordt nooit
uitgevoerd. De Microsoft 365-uitvoer maakt alleen pakketten voor prompts en niet-pipe-modellen
met expliciete instructies binnen de ingestelde limiet. Modelinstellingen, knowledge, tools,
functies, skills, rechten en afhankelijkheden worden niet functioneel overgezet.

Zonder `selection`-sectie in de config worden er geen willekeurige limieten toegepast. Met die sectie worden
componenten per type reproduceerbaar gesampled met `seed` en `limits`; `include_inactive: false`
sluit expliciet inactieve records uit. Componenten buiten de steekproef staan met reden in de
uitsluitingen, en het toegepaste selectiebeleid wordt in de rapportage opgenomen. Target's
`--agent-id`, usage-, complexiteits- en active-only-filters blijven aanvullend beschikbaar.
Die target-filters verfijnen de steekproef; sampling vindt dus eerst plaats.
`m365.manifest_version` uit de config wordt gebruikt door de Microsoft 365-uitvoer, tenzij
`--m365-manifest-version` expliciet is opgegeven.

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

Met `--output-type m365-declarative-agent` schrijft de converter in plaats daarvan
`packages/*.zip` met `manifest.json`, `declarativeAgent.json`,
iconen en `migration-provenance.json`, plus `reports/inventory.json`, `selected.json` en
`result.json`. De lokale pakketcontrole controleert alleen de ZIP-structuur; valideer het pakket
met actuele Microsoft-schema's en in een testtenant voordat je het gebruikt. De manifestmetadata
bevat voorbeeld-URL's die vóór publicatie vervangen moeten worden.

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

## Runs, validatie en rapporten

Elke `convert` krijgt een eigen map, zodat runs nooit door elkaar lopen:

```
output/
  runs.csv                                  één regel per run (Excel: puntkomma, UTF-8 BOM)
  20261207-143005_m365-test/
    REPORT.md                               leesbaar overzicht: resultaat, artefacten × validatie, problemen
    run.json                                hetzelfde als JSON (input, filters, tellingen, alle validatieresultaten)
    config.json                             kopie van de gebruikte config
    packages/*.zip                          (m365) of <agent-slug>/ (copilot-studio)
    reports/                                (m365) inventory.json, selected.json, result.json
    validation/<stap>/<artefact>.log        volledige stdout/stderr per validatie-aanroep
```

De mapnaam komt uit `run.folder_name` (standaard `{timestamp}_{name}`; beschikbaar:
`{timestamp}`, `{date}`, `{time}`, `{name}`, `{output_type}`). Bestaat de map al, dan krijgt
de nieuwe run `-2`, `-3`, … erachter. `--output` schrijft juist in één vaste map: dan worden
`run.json` en `REPORT.md` wel geschreven, maar komt er geen regel in `runs.csv`.

`config/m365_test.json` (alle secties optioneel; relatieve paden gelden vanaf de map waarin je
het commando start):

```jsonc
{
  "run": {
    "name": "m365-test",                       // komt in de mapnaam
    "input": "data/MooreGPT",
    "output_root": "output",
    "output_type": "m365-declarative-agent",
    "folder_name": "{timestamp}_{name}"
  },
  "selection": { "seed": 42, "limits": { "models": 5, "prompts": 5 }, "include_inactive": true },
  "m365": { "manifest_version": "1.19" },
  "validation": {
    "enabled": true,
    "fail_on_error": true,                     // mislukte validatie => exitcode 5
    "steps": [
      {
        "name": "wiqd-package",
        "applies_to": "package",               // package (ZIP) | agent (map) | run (één keer)
        "output_types": ["m365-declarative-agent"],
        "command": ["wiqd", "plugin", "validate", "--mode", "package", "--package-file", "{artifact}"],
        "timeout_seconds": 600
      }
    ]
  }
}
```

Validatiestappen zijn gewone commando's. Ze draaien zonder shell, per artefact, vanuit de map
waarin je het commando start. Placeholders: `{artifact}` (pad, relatief aan de werkmap als dat
kan), `{artifact_name}`, `{run_dir}` en `{output_type}`. Exitcode 0 telt als `passed`, elke
andere code als `failed`. Een ontbrekend programma geeft `error`, een te lange run `timeout`.
Let op: `wiqd --mode package` uploadt het ZIP-bestand en kan een Core-login nodig hebben. Het
oude platte formaat (`seed`/`limits`/`include_inactive`/`manifest_version` op het hoogste
niveau) wordt nog steeds geaccepteerd.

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
| 5 | Ten minste één validatiestap is mislukt (alleen als `validation.fail_on_error` aan staat) |

Bij meerdere agents geldt de ernstigste code (1 > 2 > 5 > 4 > 3 > 0). Zonder `--strict` worden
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
- **Geen echte data in git**: `.gitignore` sluit `/exports/`, `/converted/`, `/output/`,
  `/staging/` en `*.xlsx` uit. Tests en voorbeelden gebruiken uitsluitend synthetische data.

## Bekende beperkingen

- **Alleen JSON.** De MooreGPT-export is JSON. CSV/Excel als agentbron sluit niet aan op de
  export en is daarom niet geïmplementeerd. CSV wordt alleen gebruikt voor optionele usage-gegevens.
- **Bestandsinhoud van knowledge zit niet in de export.** Bestanden moeten handmatig opnieuw
  worden geüpload of via SharePoint worden gekoppeld. `knowledge.json` is een manifest.
- **Tools/actions/skills** zijn Open WebUI-functies (Python). Er is geen automatische vertaling
  naar connectors of flows. Elke integratie vraagt een ontwerpbeslissing.
- **Limieten van Copilot Studio** zijn configureerbaar en niet hard gecodeerd. Het gaat om de
  standaardwaarden voor de lengte van instructions (8000) en het aantal starters (6).
  **Controleer de actuele limieten** in de Microsoft-documentatie.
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
