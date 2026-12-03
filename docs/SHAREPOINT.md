# Archief naar SharePoint: configuratie en voorgestelde route

> **Status: alleen dry-run.** `sharepoint-upload` laat zien welk bestand naar welk pad zou gaan.
> Er is geen echte upload gebouwd en er staan geen credentials, tenant-ID's of site-ID's in deze
> repository. Alles in het onderdeel "Voorgestelde route" is **nog te verifiëren** in de actuele
> Microsoft-documentatie en met de tenantbeheerder.

## Dry-run

```bash
# Eerst controleren; de dry-run doet dat bewust niet zelf (losse stappen)
python -m mooregpt_converter validate-archive --archive ./archive
python -m mooregpt_converter sharepoint-upload --archive ./archive --dry-run
```

Uitvoer per bestand: `<pad in archief> -> <bibliotheek>/<map>/<pad in archief> (<bytes>)`.

- Elk bestand van het archief gaat mee: `_source-exports/`, alle agentmappen, het manifest en het run-report.
- Bestands- en mapnamen die SharePoint Online weigert, worden gemeld (exitcode 2). Het gaat om:
  - de tekens `" * : < > ? / \ |`;
  - een spatie aan begin of eind, of een punt aan het eind;
  - `~$`, `_vti_` en gereserveerde namen zoals `CON` of `desktop.ini`.
- Ook paden langer dan 400 tekens (sitepad + bibliotheek + map + bestand) worden gemeld.
  Agentmappen gebruiken alleen `[a-z0-9-]`. De namen in `_source-exports/` zijn de originele exportnamen.
- Staat in `archive-run-report.json` `success: false`, dan eindigt de dry-run met exitcode 5:
  zo'n archief hoort niet geüpload te worden.
- Zonder `--dry-run` weigert het commando met exitcode 1.

## Configuratie

Alleen via environment variables (zie `.env.example`). De tool leest zelf geen `.env`.

| Variabele | Betekenis | Voorbeeldformaat |
|---|---|---|
| `SHAREPOINT_SITE_URL` | site met de archiefbibliotheek, verplicht `https://` | `https://<tenant>.sharepoint.com/sites/<site>` |
| `SHAREPOINT_LIBRARY` | naam van de documentbibliotheek | `MooreGPT-archief` |
| `SHAREPOINT_FOLDER` | map binnen de bibliotheek (standaard: naam van de archiefmap) | `2025-01-archief` |

Voor een echte upload is daarnaast nodig (nog niet in code):

- **Een app-registratie in Entra ID** voor de upload, of een gedelegeerde gebruiker. De
  tenantbeheerder moet die goedkeuren.
- **Rechten, zo beperkt mogelijk.** De voorkeur heeft `Sites.Selected` (application
  permission), waarbij de app alleen schrijfrechten krijgt op de archiefsite. Breder alternatief:
  `Sites.ReadWrite.All`. *Te verifiëren:* welke variant de tenant toestaat en hoe de per-site
  toekenning daar wordt gedaan.
- **Authenticatie zonder secrets in de repository**: certificaat of managed identity via een
  secret store. Geen client secret in `.env`, code of CI-logs.
- **De bibliotheek zelf**:
  - beperkte toegang, want `original/` en `_source-exports/` bevatten persoonsgegevens;
  - versiebeheer aan;
  - een bewaar- of retentiebeleid, af te stemmen met informatiebeheer/privacy.

## Voorgestelde route: Microsoft Graph (te verifiëren)

1. **Site en drive opzoeken.** Bepaal de site-ID uit de hostnaam en het sitepad. Bepaal
   daarna de drive-ID van de documentbibliotheek, bijvoorbeeld via
   `GET /sites/{hostname}:/sites/{pad}` en `GET /sites/{site-id}/drives`.
2. **Mappen aanmaken** volgens het plan uit de dry-run.
3. **Bestanden uploaden**:
   - kleine bestanden met een eenvoudige upload: `PUT …/items/{parent-id}:/{naam}:/content`;
   - grote bestanden (zoals bulkexports) met een upload-sessie (`createUploadSession`).
   - *Te verifiëren:* de actuele grens tussen beide methoden en de maximale bestandsgrootte.
4. **Verificatie na upload.** Graph geeft per bestand een hash terug, maar dat is (volgens de
   documentatie) `quickXorHash` en geen SHA-256. Mogelijke aanpak: download elk bestand na de
   upload, of een steekproef, en vergelijk de SHA-256 met `checksum.json`. *Te verifiëren:*
   welke hash beschikbaar is en of dat volstaat voor de acceptatie.
5. **Idempotentie.** Een upload naar een bestaande map vereist expliciete bevestiging, net als
   `--force` lokaal. De bron blijft het lokale archief met de manifesten.
6. **Rapport.** Schrijf de SharePoint-URL per agentmap terug naar een upload-rapport. Raak het
   bestaande archief daarbij niet aan; dan klopt `validate-archive` daarna nog steeds.

Niet voorgesteld:

- browserautomatisering;
- het handmatig slepen van de map, omdat er dan geen controle op volledigheid is;
- synchronisatie via OneDrive.

Een handmatige upload is wel mogelijk als tussenoplossing. Vergelijk daarna het aantal
bestanden met de dry-run.

## Openstaande vragen voor de beheerders

- Welke site en bibliotheek worden het, en wie krijgt leesrechten?
- Is `Sites.Selected` toegestaan voor een app-registratie, en wie kent het siterecht toe?
- Welke bewaartermijn en welk retentielabel gelden voor dit archief?
- Moet de upload vanaf een beheerde werkplek of vanuit een pipeline met managed identity draaien?
