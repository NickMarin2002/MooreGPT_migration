# Deployment naar Copilot Studio: adapterlaag en planning

## Huidige stand

De converter en deployment zijn bewust gescheiden. `convert` schrijft alleen bestanden.
`deploy` geeft geconverteerde agentmappen door aan een adapter die de interface
`DeploymentAdapter` implementeert (`mooregpt_converter/deploy/base.py`):

```python
class DeploymentAdapter(Protocol):
    name: str

    def deploy(self, bundle: AgentBundle, dry_run: bool) -> DeploymentResult: ...
```

| Adapter | Wat het doet |
|---|---|
| `noop` (standaard) | Meldt welke agents gedeployed zouden worden. Stuurt niets. |
| `file` | Kopieert deploybare agentmappen naar `--target/<slug>/` en schrijft `deployment-manifest.json`. Dit is een overdrachtspakket voor handmatige inrichting. Overschrijft alleen met `--force`. |

Standaard worden alleen agents met `deployment_readiness = ready` doorgegeven. Met
`--include-manual-review` gaan ook `needs_manual_review`-agents mee, bijvoorbeeld voor een
overdrachtspakket. `blocked`-agents gaan nooit mee.

Exitcodes van `deploy`:
- 0: alles verwerkt;
- 3: agents overgeslagen wegens handmatige acties;
- 4: `blocked`-agents aanwezig;
- 1: fout.

## Waarom (nog) geen automatische deployment

- In deze repository en omgeving wordt nog geen Copilot Studio-, Power Platform CLI (`pac`)-
  of Dataverse-tooling gebruikt. Er is ook geen tenant- of environmentconfiguratie.
- Of een automatische route werkt, hangt af van tenantrechten, de licentie, de
  environmentinstellingen en de vraag of de betreffende interface (nog) als preview is
  gemarkeerd. Dat moet per tenant worden vastgesteld.
- Browserautomatisering om velden in Copilot Studio in te vullen wordt uitdrukkelijk niet gebruikt.

## Wat nodig is voor een echte adapter

1. **Keuze en verificatie van de interface.** Stel in de actuele Microsoft-documentatie vast
   welke ondersteunde, niet-preview route er is om een agent aan te maken en bij te werken.
   Denk aan de Power Platform CLI of Dataverse Web API en solutions. Leg vast welke commando's
   of endpoints exact worden gebruikt en of die als preview zijn gemarkeerd.
2. **Toegang.** Je hebt een Power Platform-environment nodig met Copilot Studio en een service
   principal of gebruikersaccount met de juiste rol (bijv. Environment Maker / System Customizer).
   Daarnaast is goedkeuring van de tenantbeheerder nodig.
3. **Configuratie via environment variables**, nooit in code. `COPILOT_ENVIRONMENT_URL` staat al
   als placeholder in `.env.example`. Credentials lopen via de standaardauthenticatie van de
   gekozen tool, bijvoorbeeld `pac auth` of een secret store, en nooit via deze repository.
4. **Mapping naar het doelformaat.** Het gaat om het omzetten van:
   - `agent.json` naar naam en beschrijving;
   - `instructions.md` naar instructions;
   - `conversation-starters.json` naar de bijbehorende velden van de agent of solution.

   Knowledge en tools blijven handmatig, of krijgen een eigen gefaseerde aanpak.
5. **Idempotentie en rollback.** Gebruik de bron-ID als externe sleutel. Ondersteun dry-run.
   Laat het resultaat (agent-URL) terugschrijven naar een rapport, zodat de kolom
   `Copilot-agent / URL` van de master kan worden bijgewerkt.
6. **Tests** tegen een niet-productie-environment. Unit-tests mocken de adapter.

## Kandidaatroute: Power Platform CLI (`pac copilot`)

De Power Platform CLI heeft commando's om een Copilot Studio-agent uit een template te maken.
Dit is een **kandidaat** voor een echte adapter. Er is nog niets gebouwd.

- `pac copilot extract-template`: haalt een template uit een bestaande agent. Daarmee maak je
  eenmalig een basistemplate, bijvoorbeeld van een handmatig ingerichte voorbeeldagent.
- `pac copilot create --templateFileName <bestand> --displayName <naam> --schemaName <schemanaam> --solution <solution>`:
  maakt een nieuwe agent op basis van dat template in een solution.

Mogelijke werkwijze voor een adapter:

1. Lees per `ready`-agent `agent.json`, `instructions.md` en `conversation-starters.json`.
2. Vul het template met die gegevens.
3. Roep `pac copilot create` aan. Gebruik daarbij een stabiele `--schemaName`, afgeleid van de
   bron-ID, zodat de route idempotent is.

Nog te verifiëren:

- welke velden van het template (instructions, starters, beschrijving) betrouwbaar te vullen zijn;
- of de commando's als preview zijn gemarkeerd;
- welke rechten en authenticatie (`pac auth`) in de tenant nodig zijn;
- hoe bijwerken (in plaats van aanmaken) werkt.

## Limieten van Copilot Studio

- **Instructions: 8000 tekens.** Geverifieerd in de officiële Microsoft-documentatie (Copilot
  Studio, "requirements-quotas"). Dit is de standaardwaarde van `MOOREGPT_MAX_INSTRUCTIONS_CHARS`.
- **Conversation starters: 6. Niet geverifieerd.** Deze limiet staat niet in de
  Microsoft-documentatie die we hebben gevonden. Hij is een aanname en is daarom configureerbaar
  (`MOOREGPT_MAX_CONVERSATION_STARTERS`). Controleer hem in de Copilot Studio-UI voordat je erop
  vertrouwt.

## Adapters toevoegen

Een nieuwe adapter wordt toegevoegd als klasse in `mooregpt_converter/deploy/`, geregistreerd in
`ADAPTERS` en `cli._make_adapter`. De converter zelf hoeft daarvoor niet te worden aangepast.
