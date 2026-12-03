# Archivering van alle MooreGPT-agents

Naast de migratie (`convert`) is er een tweede pipeline: het **archiveren van alle agents**. Ook
inactieve agents en agents die niet worden gemigreerd, gaan mee. Het doel is een herstelbaar
archief dat later naar één SharePoint-documentbibliotheek gaat.

De keten bestaat uit losse stappen. Een stap start de volgende nooit vanzelf:

```
archive  →  validate-archive  →  (manifest controleren)  →  sharepoint-upload --dry-run
                    └──────────→  prepare-migration (per agent, wanneer migratie start)
```

```bash
python -m mooregpt_converter archive --input ./exports --output ./archive [--usage-file usage.csv] [--force]
python -m mooregpt_converter validate-archive --archive ./archive
python -m mooregpt_converter prepare-migration --archive ./archive --agent-id <ID> --output ./converted [--dry-run] [--force]
python -m mooregpt_converter sharepoint-upload --archive ./archive --dry-run
```

## Verschil met `convert`

| | `convert` | `archive` |
|---|---|---|
| Doel | migratie naar Copilot Studio | volledig, herstelbaar archief |
| Dubbele ID, andere inhoud | nieuwste wint, de rest wordt genegeerd | **alle versies bewaard**, nieuwste primair, rest in `original/variants/` |
| Dubbele ID, identieke inhoud | nieuwste wint | één keer gearchiveerd, vastgelegd als `identical_duplicates` |
| Record zonder `id` | ongeldige invoer, overgeslagen | gearchiveerd onder `noid-<8 hex van de record-hash>`, gemeld in `missing_ids` |
| Onleesbaar exportbestand | ongeldige invoer | byte-identiek gekopieerd, gemeld als `failed` |
| `blocked`-agent | geen deployment | **wél gearchiveerd**; de migratiestatus staat los van het archiveren |

## Structuur

```
archive/
  archive-manifest.json        één record per agent
  archive-manifest.csv         idem, puntkomma-gescheiden, UTF-8 met BOM (zoals migration-summary.csv)
  archive-run-report.json      telling, fouten, duplicaten, records zonder ID
  _source-exports/
    <exportbestand>.json       elk bronbestand één keer, byte-identiek (ook onleesbare bestanden)
    checksum.json              SHA-256 per kopie
  <agent-slug>/
    original/
      record.json              het eigen record, canoniek geserialiseerd
      source.json              verwijzing per versie: bestandsnaam, index, SHA-256 van het bronbestand
      variants/<sha256>.json   alleen bij een dubbele ID met andere inhoud
    normalized/                output van de bestaande converter (writer.agent_files)
      agent.json  instructions.md  knowledge.json  tools.json  conversation-starters.json
    metadata.json
    migration-report.json
    checksum.json              SHA-256 van elk bestand in de map + van de bronbestanden
```

- **`<agent-slug>`** is gebaseerd op de agent-ID (of `noid-…`) plus 8 tekens van de SHA-256
  daarvan. De slug is uniek, stabiel en veilig op Windows en Linux.
- **Canoniek** betekent hier: JSON met gesorteerde sleutels, inspringing 2, UTF-8 zonder escapes
  en een afsluitende newline. Hetzelfde record in een bulkexport en in een single-export
  (andere opmaak of sleutelvolgorde) levert dus dezelfde hash op. De byte-identieke bron staat
  altijd in `_source-exports/`.
- **Primaire bron.** Het primaire record is de versie met de nieuwste `updated_at`. Staat
  precies dat record in meerdere exports (bulk én single), dan is de primaire bron de export met
  de nieuwste tijdstempel in de bestandsnaam. Exports zonder tijdstempel komen achteraan; bij
  gelijke stand wint het eerste bestand in naamvolgorde. Deze primaire bron wordt gebruikt voor:
  - `exported_at`;
  - `source_filename` en `source_sha256` in het manifest;
  - `prepare-migration`.

  Alle vindplaatsen blijven vastgelegd in `original/source.json` en in `metadata.json` (`source_files`).
- **Records zonder ID** worden voor `normalized/` gemapt met de gegenereerde sleutel als ID. Dat
  gebeurt op een kopie: `original/record.json` blijft exact het geëxporteerde record.

### `metadata.json`

| Veld | Betekenis |
|---|---|
| `archive_schema_version` | versie van deze structuur (`1.0`) |
| `archive_key` | agent-ID, of `noid-…` voor een record zonder ID |
| `source_system` | `MooreGPT` |
| `source_agent_id` | agent-ID uit de export; `null` bij een record zonder ID |
| `source_agent_name`, `owner` | naam van de agent en **alleen de naam** van de eigenaar (geen e-mail, geen rol) |
| `primary_source` | het bronbestand (naam, index, SHA-256) waar het primaire record vandaan komt; zie hieronder |
| `exported_at` | tijdstempel uit de naam van dát bronbestand (`models-export-<ms>.json` of `<id>-<ms>.json`); `null` als de naam geen tijdstempel bevat |
| `exported_at_source` | `"filename"` als `exported_at` uit de bestandsnaam komt, anders `null` |
| `archived_at`, `converter_version` | tijdstip en versie van de archiefrun |
| `source_format` | `open-webui-models-export (json-array)` of `(json-object)` |
| `source_files` | alle plekken waar de primaire versie is gevonden |
| `variants` | aantal afwijkende versies in `original/variants/` |
| `complexity`, `deployment_readiness`, `migration_status` | uit de bestaande converter |
| `last_used`, `runs_30d`, `unique_users_30d` | uit `--usage-file`; `null` zolang er geen usage-gegevens zijn |

### Manifest

Kolommen in `archive-manifest.json` en `archive-manifest.csv`:

- `agent_id` (leeg bij een record zonder ID), `archive_key`, `agent_name`, `owner`;
- `archive_path`, `source_filename`, `source_sha256` (van het bronbestand);
- `sha256`: SHA-256 van `original/record.json`;
- `complexity`, `deployment_readiness`, `migration_status`, `is_active`, `variants`, `archived_at`;
- `last_used`, `runs_30d`, `unique_users_30d`: leeg zonder `--usage-file`. De kolommen
  `Laatst gebruikt`, `Runs 30d` en `Unieke gebruikers 30d` uit `AgentMigratieTabel` worden gebruikt.

### `archive-run-report.json` en acceptatie

| Veld | Betekenis |
|---|---|
| `total_records` | alle records in alle leesbare exports, inclusief overlap tussen bulk- en single-exports |
| `unique_agents` = `expected_agents` | aantal unieke sleutels (ID of `noid-…`); bepaald uit de exports, nooit hard gecodeerd |
| `archived_agents` | agents waarvan de map is geschreven en de checksums direct daarna zijn geverifieerd |
| `variants` | aantal extra versies met afwijkende inhoud |
| `identical_duplicate_records` / `identical_duplicates` | records die inhoudelijk gelijk waren aan een al gevonden versie |
| `failed` / `failures` | onleesbare exportbestanden, mislukte kopieën en schrijf- of checksumfouten |
| `missing_ids`, `duplicate_ids`, `warnings` | records zonder ID en ID's met meerdere versies |
| `archived_at`, `converter_version`, `source_exports` | run-informatie en de status per bronbestand |

De telling is te controleren: `total_records` = `unique_agents` + `variants` + `identical_duplicate_records`.

Een run is **geslaagd** (`success: true`, exitcode 0) als `expected_agents == archived_agents`
en `failed == 0`. Bij onze inventaris verwachten we ongeveer 173 unieke agents. Dat getal
staat bewust nergens in de code.

| Exitcode | Betekenis bij `archive` |
|---|---|
| 0 | alles gearchiveerd |
| 1 | algemene fout, bijvoorbeeld een bestaande archiefmap zonder `--force` of een output binnen de inputmap |
| 2 | ten minste één exportbestand is onleesbaar (het is wel gekopieerd en gemeld) |
| 5 | niet alle verwachte agents zijn gearchiveerd, of een schrijf- of checksumfout |

## `validate-archive`

Controleert achteraf zonder iets te wijzigen:

- elke `checksum.json`, per agent en in `_source-exports/`: ontbrekende, gewijzigde en niet-vermelde bestanden;
- of de `sha256` in het manifest overeenkomt met `original/record.json`;
- of de bronbestanden waarnaar een agent verwijst, in `_source-exports/` staan met de juiste hash;
- of manifest-JSON, manifest-CSV, de agentmappen op schijf en `archived_agents` dezelfde agents en aantallen bevatten;
- of `expected_agents == archived_agents` en `failed == 0` in het run-report.

Exitcode 0 als alles klopt, 5 bij een afwijking en 2 als de map geen archief is.

## `prepare-migration`

1. Zoekt de agent op in het manifest, op agent-ID of op `noid-…`-sleutel.
2. Verifieert eerst de checksums van die agent en van de bijbehorende bronbestanden. Bij een
   afwijking stopt het commando met exitcode 5. Er wordt dan niets geconverteerd en niets geschreven.
3. Leest `original/record.json` (de primaire versie) en draait daarop de bestaande converter
   (`pipeline.run_records`). Output en exitcodes zijn dezelfde als bij `convert`.

De output mag niet binnen het archief vallen. Een record zonder ID kan niet worden
gemigreerd: het commando eindigt dan met exitcode 2 en het record moet eerst in MooreGPT een ID krijgen.

## Veiligheid

- **Exportbestanden worden nooit gewijzigd of verwijderd.** Ze worden alleen gelezen en
  gekopieerd. Dit wordt in de tests gecontroleerd met hashes.
- **`--output` binnen de inputmap wordt geweigerd**, en omgekeerd ook een input binnen de archiefmap.
- **Geen stille overschrijving**:
  - een bestaande, niet-lege archiefmap vereist `--force`;
  - ook met `--force` wordt alleen een map vervangen die zelf een archief is (met
    `archive-run-report.json` en uitsluitend archiefbestanden en -mappen);
  - bestanden worden exclusief aangemaakt.
- **Atomair vervangen.** Elke run schrijft eerst naar een tijdelijke map naast de doelmap
  (`<archive>.tmp-<UTC-tijdstempel>`) en draait daar `validate-archive` op. Daarna:
  - **Eerste run** (doelmap bestaat niet of is leeg): de tijdelijke map wordt hernoemd naar de
    doelmap, ook als de run fouten meldt. Het run-report laat die fouten dan zien.
  - **Vervangen met `--force`**: alleen als de validatie slaagt, wordt het bestaande archief
    hernoemd naar `<archive>.bak-<UTC-tijdstempel>` en de tijdelijke map naar `<archive>`. De
    `.bak` wordt **nooit automatisch verwijderd**. Ruim hem zelf op als het nieuwe archief is
    goedgekeurd.
  - **Mislukt of breekt de nieuwe run af**, bijvoorbeeld door een schrijffout, een onleesbaar
    bronbestand of een validatiefout, dan blijft het oude archief byte-identiek staan. De
    tijdelijke map wordt dan niet gepromoveerd en blijft staan voor onderzoek; de CLI toont het pad.
- **Persoonsgegevens**: `metadata.json`, het manifest en `normalized/` volgen de
  dataminimalisatieregels van de converter (geen e-mailadressen of rollen). `original/` en
  `_source-exports/` bevatten wél de volledige records, inclusief e-mailadressen van eigenaren.
  Dat is nodig voor herstelbaarheid. Het archief hoort daarom in een bibliotheek met beperkte
  toegang en een bewaartermijn. `archive/` staat in `.gitignore`.
