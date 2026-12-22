import secrets
from datetime import date, timedelta
from flask import current_app, g
from werkzeug.security import generate_password_hash
from sqlalchemy.engine import make_url
from sqlalchemy import (
    MetaData, Table, Column, Text, Integer, Boolean, DateTime, ForeignKey,
    create_engine, event, select, insert, delete, update, func, text, true, or_,
)
from app.normalisatie import normaliseer_email, normaliseer_telefoon
from app.taal import MAANDEN as MAANDEN_PER_TAAL, huidige_taal, vertaal

# Eén proces-brede engine; SQLAlchemy beheert zelf de connectie-pool per dialect.
_engine = None

metadata = MetaData()

reserveringen = Table(
    'reserveringen', metadata,
    Column('id', Text, primary_key=True),
    Column('naam', Text, nullable=False),
    Column('email', Text, nullable=False),
    Column('telefoon', Text, nullable=False),
    Column('datum', Text, nullable=False),
    Column('tijd', Text, nullable=False),
    Column('aantal', Integer, nullable=False),
    Column('aangemaakt_op', DateTime, server_default=func.current_timestamp()),
    Column('opmerking', Text, nullable=True),
    Column('kinderstoelen', Integer, nullable=False, server_default='0'),
    # Gezondheidsgegevens: alleen met aparte toestemming, en de dag na het bezoek gewist.
    Column('allergieen', Text, nullable=True),
    # Waar de reservering vandaan komt (zie BRONNEN) en welk personeelsaccount hem invoerde.
    Column('bron', Text, nullable=False, server_default='online'),
    Column('ingevoerd_door', Text, nullable=True),
    # verwacht, gearriveerd of no_show (zie STATUSSEN); een no-show telt niet mee in de bezetting.
    Column('status', Text, nullable=False, server_default='verwacht'),
    Column('taal', Text, nullable=False, server_default='nl'),  # taal van de gast, voor de mails
    Column('herinnering_verstuurd', DateTime, nullable=True),  # wanneer de herinneringsmail is verstuurd
    Column('gewijzigd_op', DateTime, nullable=True),  # wanneer de gast de reservering voor het laatst wijzigde
)

BRONNEN = ('online', 'ai', 'telefoon', 'binnenloper')

# Welke tafel(s) bij een reservering horen. Een groep kan meerdere tafels krijgen.
# De code verwijdert toewijzingen zelf mee met een reservering, want SQLite handhaaft
# foreign keys standaard niet; ON DELETE CASCADE is een extra vangnet op Postgres.
tafeltoewijzingen = Table(
    'tafeltoewijzingen', metadata,
    Column('reservering_id', Text, ForeignKey('reserveringen.id', ondelete='CASCADE'), primary_key=True),
    Column('tafel', Text, primary_key=True),
)

# Tafels die op een dag niet gebruikt kunnen worden (kapot, of nodig voor iets anders).
# Ze krijgen geen voorstel en gelden niet als vrije plek; wie er al staat, houdt zijn tafel.
tafels_buiten_gebruik = Table(
    'tafels_buiten_gebruik', metadata,
    Column('datum', Text, primary_key=True),  # 'YYYY-MM-DD'
    Column('tafel', Text, primary_key=True),
    Column('door', Text, nullable=True),  # gebruikersnaam van de beheerder
)

# Per dag en per bron een telling zonder namen, zodat de cijfers blijven als de reserveringen
# na de bewaartermijn zijn verwijderd. Wordt gevuld vlak voordat oude reserveringen weggaan.
dagtellingen = Table(
    'dagtellingen', metadata,
    Column('datum', Text, primary_key=True),  # 'YYYY-MM-DD', zoals reserveringen.datum
    Column('bron', Text, primary_key=True),  # zie BRONNEN
    Column('reserveringen', Integer, nullable=False, server_default='0'),  # alle, ook no-shows
    Column('gasten', Integer, nullable=False, server_default='0'),  # personen, zonder no-shows
    Column('no_shows', Integer, nullable=False, server_default='0'),  # reserveringen met status no_show
)

personeel = Table(
    'personeel', metadata,
    Column('id', Integer, primary_key=True, autoincrement=True),
    Column('gebruikersnaam', Text, unique=True, nullable=False),
    Column('wachtwoord_hash', Text, nullable=False),
    Column('rol', Text, nullable=False, server_default='medewerker'),
    Column('actief', Boolean, nullable=False, server_default=true()),
    Column('taal', Text, nullable=False, server_default='nl'),  # taal van de personeelspagina's
)

ROLLEN = ('beheerder', 'medewerker')
STATUSSEN = ('verwacht', 'gearriveerd', 'no_show')
NIET_GEKOMEN = 'no_show'

class CapaciteitVolFout(Exception):
    """Geen ruimte meer op het gevraagde tijdslot. `vrij` is het aantal resterende plekken (kan <= 0 zijn)."""
    def __init__(self, vrij):
        self.vrij = vrij
        super().__init__(f"Geen capaciteit: nog {vrij} plek(ken) vrij.")

class TafelsVolFout(Exception):
    """
    De groep past qua plekken nog wel, maar op dit tijdstip is er geen passende tafel (of combinatie)
    meer vrij. Het bericht is Nederlands en bedoeld voor de logs; de gast krijgt een eigen zin.
    """
    bericht = "Bijna vol: geen passende tafel vrij."

    def __init__(self):
        super().__init__(self.bericht)

class KinderstoelVolFout(Exception):
    """Alle kinderstoelen zijn tijdens (een deel van) de zitduur al gereserveerd."""
    bericht = ("Op deze tijd zijn alle kinderstoelen al gereserveerd. "
               "Kies een andere tijd, of bel ons, dan zoeken we samen een oplossing.")

    def __init__(self):
        super().__init__(self.bericht)

    def vertaald(self):
        return vertaal(self.bericht)

MAANDEN = ("januari", "februari", "maart", "april", "mei", "juni", "juli",
           "augustus", "september", "oktober", "november", "december")

class DubbeleReserveringFout(Exception):
    """
    Deze gast heeft al een reservering op dezelfde datum en tijd. `bericht` is geschikt voor de gast
    (Nederlands); vertaald() geeft hem in de taal van het verzoek.
    """
    SJABLOON = ("Je hebt al een reservering op {datum} om {tijd}. "
                "Die staat genoteerd, je hoeft niets opnieuw te doen. Wil je iets wijzigen? "
                "Gebruik de link in je bevestigingsmail of bel het restaurant.")

    def __init__(self, datum, tijd):
        self.dag = date.fromisoformat(datum)
        self.tijd = tijd
        self.bericht = self.SJABLOON.format(datum=f"{self.dag.day} {MAANDEN[self.dag.month - 1]}", tijd=tijd)
        super().__init__(self.bericht)

    def vertaald(self):
        taal = huidige_taal()
        datum = f"{self.dag.day} {MAANDEN_PER_TAAL[taal][self.dag.month - 1]}"
        return vertaal(self.SJABLOON, taal=taal, datum=datum, tijd=self.tijd)

def init_db_pool(app):
    """
    Maakt de SQLAlchemy-engine op basis van DATABASE_URL (sqlite:/// of postgresql://).
    Alle CRUD-queries in dit bestand zijn dialect-onafhankelijk via SQLAlchemy Core; alleen
    de capaciteitslock (hieronder) blijft per-database anders, want dat is inherent zo.
    """
    global _engine
    if _engine is not None:
        return
    # hide_parameters: een databasefout in de logs toont de SQL zonder de ingevulde waarden
    # (naam, e-mail, telefoon, allergieën), zodat er geen gastgegevens in tracebacks belanden.
    _engine = create_engine(app.config['DATABASE_URL'], hide_parameters=True)

    @event.listens_for(_engine, "connect")
    def _sqlite_dbapi_autocommit(dbapi_connection, connection_record):
        # Laat SQLAlchemy zelf BEGIN/COMMIT sturen i.p.v. pysqlite's eigen impliciete transacties.
        if _engine.dialect.name == 'sqlite':
            dbapi_connection.isolation_level = None

    @event.listens_for(_engine, "begin")
    def _sqlite_begin(conn):
        if conn.engine.dialect.name == 'sqlite':
            statement = "BEGIN EXCLUSIVE" if conn.info.pop('exclusieve_lock', False) else "BEGIN"
            conn.exec_driver_sql(statement)

def get_db():
    """Geeft de connectie voor de huidige Flask-appcontext (request of handmatige app_context())."""
    if _engine is None:
        raise RuntimeError("Database-engine is niet geïnitialiseerd; roep init_db_pool(app) aan in create_app().")
    if 'db' not in g:
        g.db = _engine.connect()
    return g.db

def close_db(e=None):
    """Teardown-hook: geeft de connectie terug aan de pool van de engine."""
    db = g.pop('db', None)
    if db is not None:
        db.close()

def minuten_van(tijd):
    """'19:30' wordt 1170: minuten sinds middernacht."""
    uur, minuut = str(tijd).split(':')[:2]
    return int(uur) * 60 + int(minuut)

def piekbezetting(bestaande, start, zitduur):
    """
    Hoogste aantal gasten dat tegelijk aan tafel zit tijdens [start, start + zitduur).
    `bestaande` is een lijst (begin_in_minuten, aantal) van reserveringen op dezelfde dag;
    elke reservering bezet [begin, begin + zitduur). De bezetting kan alleen stijgen op het
    begin van een reservering, dus het volstaat om op die momenten (en op `start`) te tellen.
    """
    eind = start + zitduur
    momenten = {start} | {begin for begin, _ in bestaande if start <= begin < eind}
    return max(
        sum(aantal for begin, aantal in bestaande if begin <= moment < begin + zitduur)
        for moment in momenten
    )

def drukte_bij(conn, datum, tijd, zitduur_minuten):
    """
    Hoeveel gasten en kinderstoelen er al tegelijk zijn tijdens [tijd, tijd + zitduur) op `datum`.
    Alleen lezen; voor de waarschuwing bij een reservering door het personeel.
    """
    with conn.begin():
        rijen = conn.execute(
            select(reserveringen.c.tijd, reserveringen.c.aantal, reserveringen.c.kinderstoelen)
            .where(reserveringen.c.datum == datum, reserveringen.c.status != NIET_GEKOMEN)
        ).all()
    start = minuten_van(tijd)
    gasten = piekbezetting([(minuten_van(r.tijd), r.aantal) for r in rijen], start, zitduur_minuten)
    stoelen = piekbezetting([(minuten_van(r.tijd), r.kinderstoelen) for r in rijen], start, zitduur_minuten)
    return gasten, stoelen

def bezetting_op(conn, datum, behalve=None):
    """
    Lijst (begin_in_minuten, aantal) van alle reserveringen op deze dag, voor piekbezetting().
    Een no-show telt niet mee: zijn plaatsen komen weer vrij.
    Met `behalve` (een reservering-id) telt die reservering niet mee: bij wijzigen houdt de gast
    zijn eigen plaatsen niet bezet.
    """
    with conn.begin():
        return _bezetting(conn, datum, reserveringen.c.aantal, behalve)

def _bezetting(conn, datum, kolom, behalve=None):
    """(begin_in_minuten, waarde van `kolom`) per reservering op `datum`, zonder no-shows en zonder `behalve`."""
    query = select(reserveringen.c.tijd, kolom).where(
        reserveringen.c.datum == datum, reserveringen.c.status != NIET_GEKOMEN)
    if behalve is not None:
        query = query.where(reserveringen.c.id != behalve)
    return [(minuten_van(rij[0]), rij[1]) for rij in conn.execute(query)]

class OnbekendeTafelFout(Exception):
    """Een tafelnummer staat niet op de plattegrond. vertaald() geeft de melding in de taal van het verzoek."""
    SJABLOON = "Onbekende tafel: {tafels}."

    def __init__(self, tafels):
        self.tafels = ', '.join(tafels)
        self.bericht = self.SJABLOON.format(tafels=self.tafels)
        super().__init__(self.bericht)

    def vertaald(self):
        return vertaal(self.SJABLOON, tafels=self.tafels)

class TafelBezetFout(Exception):
    """De tafel hoort al bij een andere reservering die in dezelfde zitduur valt."""
    SJABLOON = "Tafel {tafel} is al toegewezen aan een reservering van {tijd}."

    def __init__(self, tafel, tijd):
        self.tafel, self.tijd = tafel, tijd
        self.bericht = self.SJABLOON.format(tafel=tafel, tijd=tijd)
        super().__init__(self.bericht)

    def vertaald(self):
        return vertaal(self.SJABLOON, tafel=self.tafel, tijd=self.tijd)

class GeenReserveringFout(Exception):
    """De reservering bestaat niet (meer)."""
    bericht = "Deze reservering bestaat niet meer. Ververs de pagina."

def wijs_tafels_toe(conn, reservering_id, tafels, plattegrond, zitduur_minuten):
    """
    Zet de tafels van een reservering; wat er stond wordt vervangen, een lege lijst maakt haar los.
    Weigert een tafel die al bij een andere reservering hoort die in dezelfde zitduur valt.
    Geeft een waarschuwing terug als er minder stoelen zijn dan gasten, anders None.

    Draait onder dezelfde daglock als verwerk_reservering, zodat twee mensen die tegelijk
    dezelfde tafel toewijzen niet allebei slagen.
    """
    tafels = list(dict.fromkeys(tafels))  # dubbele weg, volgorde behouden
    onbekend = [tafel for tafel in tafels if plattegrond.tafel(tafel) is None]
    if onbekend:
        raise OnbekendeTafelFout(onbekend)

    dialect = conn.engine.dialect.name
    if dialect == 'sqlite':
        conn.info['exclusieve_lock'] = True

    with conn.begin():
        reservering = conn.execute(
            select(reserveringen).where(reserveringen.c.id == reservering_id)
        ).mappings().first()
        if reservering is None:
            raise GeenReserveringFout()
        if dialect == 'postgresql':
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            conn.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('reservering_slot'), hashtext(:sleutel))"),
                {'sleutel': reservering['datum']}  # zelfde sleutel als verwerk_reservering
            )

        start = minuten_van(reservering['tijd'])
        anderen = conn.execute(
            select(tafeltoewijzingen.c.tafel, reserveringen.c.tijd)
            .join(reserveringen, reserveringen.c.id == tafeltoewijzingen.c.reservering_id)
            .where(
                reserveringen.c.datum == reservering['datum'],
                tafeltoewijzingen.c.reservering_id != reservering_id,
                reserveringen.c.status != NIET_GEKOMEN,  # een no-show bezet geen tafel meer
            )
        )
        for rij in anderen:
            if rij.tafel in tafels and abs(minuten_van(rij.tijd) - start) < zitduur_minuten:
                raise TafelBezetFout(rij.tafel, rij.tijd)

        conn.execute(delete(tafeltoewijzingen).where(tafeltoewijzingen.c.reservering_id == reservering_id))
        if tafels:
            conn.execute(
                insert(tafeltoewijzingen),
                [{'reservering_id': reservering_id, 'tafel': tafel} for tafel in tafels],
            )

    stoelen = sum(plattegrond.tafel(tafel).stoelen for tafel in tafels)
    if tafels and stoelen < reservering['aantal']:
        return vertaal("Let op: {stoelen} stoelen voor {gasten} gasten.", stoelen=stoelen, gasten=reservering['aantal'])
    return None

def haal_toewijzingen_op(conn, datum=None):
    """Tafels per reservering op deze datum (of alle datums bij None): {reservering_id: [tafel, ...]}."""
    with conn.begin():
        return _toewijzingen_op(conn, datum)

def _buiten_gebruik_op(conn, datum):
    """Tafelnummers die op deze dag buiten gebruik zijn, binnen de lopende transactie."""
    return frozenset(conn.execute(
        select(tafels_buiten_gebruik.c.tafel).where(tafels_buiten_gebruik.c.datum == datum)
    ).scalars())

def haal_buiten_gebruik_op(conn, datum):
    """Tafelnummers die op deze dag buiten gebruik zijn (zie zet_buiten_gebruik)."""
    with conn.begin():
        return _buiten_gebruik_op(conn, datum)

def zet_buiten_gebruik(conn, datum, tafel, aan, door=None):
    """
    Zet een tafel op deze dag buiten gebruik (`aan` True) of weer in gebruik (`aan` False).
    Twee keer hetzelfde zetten doet niets en geeft geen fout.
    """
    with conn.begin():
        if aan:
            bestaand = conn.execute(
                select(tafels_buiten_gebruik.c.tafel).where(
                    tafels_buiten_gebruik.c.datum == datum, tafels_buiten_gebruik.c.tafel == tafel)
            ).first()
            if bestaand is None:
                conn.execute(insert(tafels_buiten_gebruik).values(datum=datum, tafel=tafel, door=door))
        else:
            conn.execute(delete(tafels_buiten_gebruik).where(
                tafels_buiten_gebruik.c.datum == datum, tafels_buiten_gebruik.c.tafel == tafel))

def is_zelfde_gast(a, b):
    """
    True als twee reserveringen (mappings met email en telefoon) bij dezelfde gast horen:
    hetzelfde e-mailadres of telefoonnummer, na normalisatie. De naam telt niet mee:
    twee verschillende gasten kunnen dezelfde naam hebben. Een leeg e-mailadres of telefoonnummer
    (mogelijk bij een reservering door het personeel) telt nooit als gelijk.
    """
    email_a, email_b = normaliseer_email(a['email'] or ''), normaliseer_email(b['email'] or '')
    tel_a, tel_b = normaliseer_telefoon(a['telefoon'] or ''), normaliseer_telefoon(b['telefoon'] or '')
    return bool((email_a and email_a == email_b) or (tel_a and tel_a == tel_b))

def _heeft_al_reservering(conn, gast, datum, tijd, behalve=None):
    """
    Zoekt een bestaande reservering van dezelfde gast op exact dezelfde datum en tijd.
    Vergelijkt in Python in plaats van in SQL, zodat het op SQLite en Postgres precies gelijk werkt.
    Met `behalve` (een reservering-id) telt die reservering zelf niet mee, voor het wijzigen.
    """
    query = select(reserveringen.c.naam, reserveringen.c.email, reserveringen.c.telefoon).where(
        reserveringen.c.datum == datum, reserveringen.c.tijd == tijd
    )
    if behalve is not None:
        query = query.where(reserveringen.c.id != behalve)
    bestaande = conn.execute(query).mappings()
    return any(is_zelfde_gast(rij, gast) for rij in bestaande)

def _reserveringen_op(conn, datum=None):
    """
    De reserveringen (op tijd) binnen de lopende transactie. haal_reserveringen_op() opent er zelf
    een, en dat mag niet binnen de lock van verwerk_reservering().
    """
    query = select(reserveringen)
    if datum:
        query = query.where(reserveringen.c.datum == datum).order_by(reserveringen.c.tijd.asc())
    else:
        query = query.order_by(reserveringen.c.datum.desc(), reserveringen.c.tijd.asc())
    return conn.execute(query).mappings().all()

def _toewijzingen_op(conn, datum=None):
    """{reservering_id: [tafel, ...]} binnen de lopende transactie (zie haal_toewijzingen_op)."""
    query = (
        select(tafeltoewijzingen.c.reservering_id, tafeltoewijzingen.c.tafel)
        .join(reserveringen, reserveringen.c.id == tafeltoewijzingen.c.reservering_id)
        .order_by(tafeltoewijzingen.c.reservering_id, tafeltoewijzingen.c.tafel)
    )
    if datum:
        query = query.where(reserveringen.c.datum == datum)
    toewijzingen = {}
    for reservering_id, tafel in conn.execute(query).all():
        toewijzingen.setdefault(reservering_id, []).append(tafel)
    return toewijzingen

def _controleer_tafel(conn, datum, tijd, aantal, tafels, zitduur_minuten, behalve=None):
    """
    Controleert of er op dit tijdstip nog een passende tafel of combinatie vrij is voor `aantal` gasten.
    Leest de reserveringen en de tafels van die dag binnen de lopende transactie: de lock op de dag is
    dan al genomen, dus twee gelijktijdige boekingen kunnen niet allebei dezelfde tafel krijgen.
    Zonder passende tafel volgt TafelsVolFout; met `behalve` (een reservering-id) telt de eigen
    reservering niet mee, zodat de gast die alleen het aantal wijzigt zijn eigen tafelruimte houdt.
    `tafels` is (plattegrond, tafelvoorstel[, minuten dat een tafel bezet is]); zonder dat laatste
    getal geldt `zitduur_minuten`. Een tafel die die dag buiten gebruik is, telt niet mee als plek.
    """
    from app.tafelvoorstel import past_nog  # hier, want app.tafelvoorstel leest zelf uit deze module

    plattegrond, voorstel, *rest = tafels
    if not past_nog(_reserveringen_op(conn, datum), _toewijzingen_op(conn, datum), plattegrond, voorstel,
                    rest[0] if rest else (zitduur_minuten or 1), tijd, aantal, behalve=behalve,
                    buiten_gebruik=_buiten_gebruik_op(conn, datum)):
        raise TafelsVolFout()

def verwerk_reservering(conn, max_capaciteit, naam, email, telefoon, datum, tijd, aantal, zitduur_minuten=None,
                        kinderstoelen=0, max_kinderstoelen=None, opmerking=None, allergieen=None,
                        bron='online', ingevoerd_door=None, taal='nl', tafels=None):
    """
    Enige plek waar een reservering wordt weggeschreven. Wordt door web.py (formulier)
    en api.py (AI-webhook) gebruikt zodat de capaciteitsregel maar op één plek staat.

    Met `zitduur_minuten` telt elke reservering zo lang mee: `max_capaciteit` is dan het
    maximale aantal gasten tegelijk aan tafel. Zonder zitduur (None) tellen alleen
    reserveringen op exact hetzelfde tijdstip mee (oud gedrag, nog gebruikt in tests).

    Met `max_kinderstoelen` (het aantal in het restaurant) telt het systeem ook de kinderstoelen
    over de zitduur. Passen ze niet meer, dan volgt KinderstoelVolFout. Zonder `max_kinderstoelen`
    (None) wordt dat niet gecontroleerd.

    Een no-show (status 'no_show') telt niet mee voor gasten en kinderstoelen.

    `taal` is de taal van de gast ('en', 'nl' of 'id'); daarin gaan de mails.

    Met `max_capaciteit` None (reservering door het personeel) wordt de capaciteit niet afgedwongen;
    het personeel krijgt vooraf een waarschuwing via drukte_bij().

    Met `tafels` ((plattegrond, tafelvoorstel[, minuten dat een tafel bezet is])) controleert het systeem
    binnen dezelfde lock ook of er op dit tijdstip nog een passende tafel of combinatie vrij is, met de
    reserveringen en de tafels van die dag. Past de groep nergens meer, dan volgt TafelsVolFout. Zonder
    plattegrond (None) of bij het personeel (`max_capaciteit` None) wordt dit niet gecontroleerd.

    Heeft dezelfde gast al een reservering op deze datum en tijd, dan volgt DubbeleReserveringFout.
    Die controle draait binnen dezelfde lock als de capaciteit, zodat een herhaalde of gelijktijdige
    poging nooit een tweede boeking oplevert.

    De check + insert moet atomisch zijn t.o.v. gelijktijdige boekingen op hetzelfde slot.
    SQLAlchemy Core abstraheert de queries zelf, maar de serialisatie-mechanismen verschillen
    onvermijdelijk per database: SQLite grijpt een exclusieve bestandslock (BEGIN EXCLUSIVE,
    afgedwongen via de 'begin'-event in init_db_pool), Postgres gebruikt een sessie-advisory-
    lock op de datum met een lock_timeout zodat een aanvraag bij hoge contentie
    faalt in plaats van te blijven hangen. Beide geven de lock automatisch vrij bij commit of
    rollback van de transactie; bij CapaciteitVolFout rollt `with conn.begin():` terug.
    """
    dialect = conn.engine.dialect.name
    if dialect == 'sqlite':
        conn.info['exclusieve_lock'] = True

    with conn.begin():
        _lock_dag(conn, datum)

        if _heeft_al_reservering(conn, {'naam': naam, 'email': email, 'telefoon': telefoon}, datum, tijd):
            raise DubbeleReserveringFout(datum, tijd)

        if zitduur_minuten is None:
            huidige_gasten = conn.execute(
                select(func.sum(reserveringen.c.aantal)).where(
                    reserveringen.c.datum == datum, reserveringen.c.tijd == tijd,
                    reserveringen.c.status != NIET_GEKOMEN,
                )
            ).scalar() or 0
        else:
            bestaande = [
                (minuten_van(rij.tijd), rij.aantal)
                for rij in conn.execute(
                    select(reserveringen.c.tijd, reserveringen.c.aantal).where(
                        reserveringen.c.datum == datum, reserveringen.c.status != NIET_GEKOMEN
                    )
                )
            ]
            huidige_gasten = piekbezetting(bestaande, minuten_van(tijd), zitduur_minuten)

        if max_capaciteit is not None and huidige_gasten + aantal > max_capaciteit:
            raise CapaciteitVolFout(max_capaciteit - huidige_gasten)

        if kinderstoelen and max_kinderstoelen is not None:
            stoelen = [
                (minuten_van(rij.tijd), rij.kinderstoelen)
                for rij in conn.execute(
                    select(reserveringen.c.tijd, reserveringen.c.kinderstoelen).where(
                        reserveringen.c.datum == datum, reserveringen.c.kinderstoelen > 0,
                        reserveringen.c.status != NIET_GEKOMEN,
                    )
                )
            ]
            in_gebruik = piekbezetting(stoelen, minuten_van(tijd), zitduur_minuten or 1) if stoelen else 0
            if in_gebruik + kinderstoelen > max_kinderstoelen:
                raise KinderstoelVolFout()

        if tafels is not None and max_capaciteit is not None:
            _controleer_tafel(conn, datum, tijd, aantal, tafels, zitduur_minuten)

        unieke_id = secrets.token_urlsafe(16)
        conn.execute(
            insert(reserveringen).values(
                id=unieke_id, naam=naam, email=email, telefoon=telefoon,
                datum=datum, tijd=tijd, aantal=aantal,
                kinderstoelen=kinderstoelen, opmerking=opmerking or None, allergieen=allergieen or None,
                bron=bron, ingevoerd_door=ingevoerd_door, taal=taal,
            )
        )

    return unieke_id

def _lock_dag(conn, datum):
    """
    Postgres: wacht op de advisory-lock voor deze dag (zie verwerk_reservering). Op SQLite doet de
    exclusieve transactie hetzelfde; die moet de aanroeper voor conn.begin() aanzetten.
    """
    if conn.engine.dialect.name == 'postgresql':
        conn.execute(text("SET LOCAL lock_timeout = '5s'"))
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('reservering_slot'), hashtext(:sleutel))"),
            {'sleutel': datum}  # per dag: met een zitduur overlappen tijden elkaar
        )

class NietMeerWijzigbaarFout(Exception):
    """De reservering is intussen geannuleerd, of de gast is er al (of kwam niet)."""

def wijzig_reservering(conn, reservering_id, max_capaciteit, datum, tijd, aantal, zitduur_minuten,
                       max_kinderstoelen=None, taal=None, tafels=None):
    """
    Zet een bestaande reservering (status 'verwacht') op een nieuwe datum, tijd en/of aantal personen,
    met dezelfde controles als verwerk_reservering(): dubbele boeking, gasten tegelijk en kinderstoelen.
    De reservering telt daarbij zelf niet mee, dus wie alleen het aantal verandert, houdt zijn plek.
    Met `tafels` ((plattegrond, tafelvoorstel[, minuten dat een tafel bezet is])) geldt dat ook voor de
    tafels: past de groep op de nieuwe tijd nergens meer, dan volgt TafelsVolFout en blijft de reservering
    zoals hij was.

    Na het wijzigen:
    - verliest de reservering haar tafels op de plattegrond (het personeel wijst opnieuw toe);
    - staat gewijzigd_op op nu, zodat het overzicht hem als gewijzigd toont;
    - is herinnering_verstuurd weer leeg als de datum is veranderd, zodat de gast voor de nieuwe dag
      weer een herinnering kan krijgen;
    - gaan de mails in `taal` (de taal waarin de gast wijzigde), als die is meegegeven.

    Fouten: NietMeerWijzigbaarFout, DubbeleReserveringFout, CapaciteitVolFout of KinderstoelVolFout;
    bij een fout blijft alles zoals het was. Geeft de reservering na de wijziging terug.

    Lock: dezelfde als bij een nieuwe reservering, op de nieuwe datum. Op SQLite is de hele database
    vergrendeld; op Postgres de nieuwe dag. Dat volstaat: de oude dag krijgt er alleen plek bij.
    """
    if conn.engine.dialect.name == 'sqlite':
        conn.info['exclusieve_lock'] = True

    with conn.begin():
        _lock_dag(conn, datum)
        oud = conn.execute(
            select(reserveringen).where(reserveringen.c.id == reservering_id)
        ).mappings().first()
        if oud is None or oud['status'] != 'verwacht':
            raise NietMeerWijzigbaarFout()

        if _heeft_al_reservering(conn, oud, datum, tijd, behalve=reservering_id):
            raise DubbeleReserveringFout(datum, tijd)

        start = minuten_van(tijd)
        huidige_gasten = piekbezetting(
            _bezetting(conn, datum, reserveringen.c.aantal, reservering_id), start, zitduur_minuten)
        if max_capaciteit is not None and huidige_gasten + aantal > max_capaciteit:
            raise CapaciteitVolFout(max_capaciteit - huidige_gasten)

        if oud['kinderstoelen'] and max_kinderstoelen is not None:
            stoelen = [s for s in _bezetting(conn, datum, reserveringen.c.kinderstoelen, reservering_id) if s[1]]
            in_gebruik = piekbezetting(stoelen, start, zitduur_minuten) if stoelen else 0
            if in_gebruik + oud['kinderstoelen'] > max_kinderstoelen:
                raise KinderstoelVolFout()

        if tafels is not None and max_capaciteit is not None:
            _controleer_tafel(conn, datum, tijd, aantal, tafels, zitduur_minuten, behalve=reservering_id)

        waarden = {'datum': datum, 'tijd': tijd, 'aantal': aantal, 'gewijzigd_op': func.current_timestamp()}
        if datum != oud['datum']:
            waarden['herinnering_verstuurd'] = None
        if taal:
            waarden['taal'] = taal
        conn.execute(update(reserveringen).where(reserveringen.c.id == reservering_id).values(**waarden))
        conn.execute(delete(tafeltoewijzingen).where(tafeltoewijzingen.c.reservering_id == reservering_id))
        return conn.execute(
            select(reserveringen).where(reserveringen.c.id == reservering_id)
        ).mappings().first()

def tellingen_per_dag(conn, van, tot):
    """
    Per datum ('YYYY-MM-DD', van t/m tot) en bron: {'reserveringen', 'gasten', 'no_shows'}, voor de cijfers.
    Telt de reserveringen die er nog zijn en de dagtellingen van verwijderde reserveringen bij elkaar op;
    een reservering staat altijd maar in een van de twee. Gasten zonder no-shows. Geeft {(datum, bron): {...}}.
    """
    tellingen = {}
    with conn.begin():
        for rij in conn.execute(
            select(reserveringen.c.datum, reserveringen.c.bron, reserveringen.c.aantal, reserveringen.c.status)
            .where(reserveringen.c.datum >= van, reserveringen.c.datum <= tot)
        ):
            telling = tellingen.setdefault((rij.datum, rij.bron), {'reserveringen': 0, 'gasten': 0, 'no_shows': 0})
            telling['reserveringen'] += 1
            if rij.status == NIET_GEKOMEN:
                telling['no_shows'] += 1
            else:
                telling['gasten'] += rij.aantal
        for rij in conn.execute(
            select(dagtellingen).where(dagtellingen.c.datum >= van, dagtellingen.c.datum <= tot)
        ).mappings():
            telling = tellingen.setdefault((rij['datum'], rij['bron']), {'reserveringen': 0, 'gasten': 0, 'no_shows': 0})
            for kolom in ('reserveringen', 'gasten', 'no_shows'):
                telling[kolom] += rij[kolom]
    return tellingen

def bezoeken_tussen(conn, van, tot):
    """(datum, tijd, aantal) van de reserveringen van van t/m tot, zonder no-shows: voor de drukste tijden."""
    with conn.begin():
        return [tuple(rij) for rij in conn.execute(
            select(reserveringen.c.datum, reserveringen.c.tijd, reserveringen.c.aantal).where(
                reserveringen.c.datum >= van, reserveringen.c.datum <= tot, reserveringen.c.status != NIET_GEKOMEN)
        )]

def zoek_dubbele_reserveringen(conn, vanaf):
    """
    Alleen lezen: groepen reserveringen vanaf `vanaf` ('YYYY-MM-DD') die bij dezelfde gast op
    dezelfde datum en tijd horen: hetzelfde e-mailadres of telefoonnummer volgens is_zelfde_gast.
    De naam telt niet mee, net als bij het boeken. Elke groep is een lijst rijen, oudste eerst.
    """
    with conn.begin():
        rijen = conn.execute(
            select(reserveringen).where(reserveringen.c.datum >= vanaf).order_by(
                reserveringen.c.datum, reserveringen.c.tijd, reserveringen.c.aangemaakt_op, reserveringen.c.id
            )
        ).mappings().all()
    per_tijdstip = {}
    for rij in rijen:
        per_tijdstip.setdefault((rij['datum'], rij['tijd']), []).append(rij)
    groepen = []
    for rijen_op_tijdstip in per_tijdstip.values():
        restant = list(rijen_op_tijdstip)
        while restant:
            groep = [restant.pop(0)]
            # Blijf aanvullen: A en C kunnen via B bij elkaar horen (zelfde mail, dan zelfde telefoon).
            gevonden = True
            while gevonden:
                gevonden = [r for r in restant if any(is_zelfde_gast(r, g) for g in groep)]
                for r in gevonden:
                    restant.remove(r)
                groep.extend(gevonden)
            if len(groep) > 1:
                groepen.append(groep)
    return groepen

def haal_personeel_op(conn, gebruikersnaam):
    with conn.begin():
        return conn.execute(
            select(personeel).where(personeel.c.gebruikersnaam == gebruikersnaam)
        ).mappings().first()

def haal_reserveringen_op(conn, datum=None):
    with conn.begin():
        return _reserveringen_op(conn, datum)

def haal_reserveringen_vanaf(conn, vanaf):
    """Alle reserveringen op of na `vanaf` ('YYYY-MM-DD'), op datum en tijd; voor het zoeken."""
    query = (select(reserveringen).where(reserveringen.c.datum >= vanaf)
             .order_by(reserveringen.c.datum.asc(), reserveringen.c.tijd.asc(), reserveringen.c.naam.asc()))
    with conn.begin():
        return conn.execute(query).mappings().all()

def haal_reservering_op(conn, reservering_id):
    with conn.begin():
        return conn.execute(
            select(reserveringen).where(reserveringen.c.id == reservering_id)
        ).mappings().first()

def zet_status(conn, reservering_id, status):
    """
    Zet de status van een reservering (zie STATUSSEN). Geeft GeenReserveringFout als die niet bestaat.
    Een no-show verliest zijn tafels; terug op verwacht krijgt hij een nieuw voorstel.
    """
    if status not in STATUSSEN:
        raise ValueError(f"Onbekende status: {status}")
    with conn.begin():
        resultaat = conn.execute(
            update(reserveringen).where(reserveringen.c.id == reservering_id).values(status=status)
        )
        if status == NIET_GEKOMEN:
            # In dezelfde transactie: de tafels komen vrij en kunnen naar een andere reservering.
            conn.execute(delete(tafeltoewijzingen).where(tafeltoewijzingen.c.reservering_id == reservering_id))
    if resultaat.rowcount == 0:
        raise GeenReserveringFout()

def verwijder_reservering(conn, reservering_id):
    with conn.begin():
        conn.execute(delete(tafeltoewijzingen).where(tafeltoewijzingen.c.reservering_id == reservering_id))
        conn.execute(delete(reserveringen).where(reserveringen.c.id == reservering_id))

def _retentiegrens():
    """
    Grensdatum voor de bewaartermijn (RETENTIE_DAGEN_AVG) als 'YYYY-MM-DD'-tekst.
    `datum` is een Text-kolom; tekst-met-tekst vergelijken werkt op SQLite en Postgres gelijk,
    en ISO-datums sorteren als tekst in de juiste volgorde.
    """
    retentie_dagen = int(current_app.config['RETENTIE_DAGEN_AVG'])
    return (date.today() - timedelta(days=retentie_dagen)).isoformat()

def _bewaar_dagtellingen(conn, grens):
    """
    Telt per dag en bron de reserveringen met een datum voor `grens` en telt ze op bij dagtellingen.
    Alleen aantallen, geen namen of andere gegevens van gasten. Draait in de transactie van de aanroeper,
    vlak voor het verwijderen, zodat elke reservering precies een keer wordt meegeteld.
    """
    tellingen = {}
    for rij in conn.execute(
        select(reserveringen.c.datum, reserveringen.c.bron, reserveringen.c.aantal, reserveringen.c.status)
        .where(reserveringen.c.datum < grens)
    ):
        telling = tellingen.setdefault((rij.datum, rij.bron), {'reserveringen': 0, 'gasten': 0, 'no_shows': 0})
        telling['reserveringen'] += 1
        if rij.status == NIET_GEKOMEN:
            telling['no_shows'] += 1
        else:
            telling['gasten'] += rij.aantal
    for (datum, bron), telling in sorted(tellingen.items()):
        sleutel = (dagtellingen.c.datum == datum, dagtellingen.c.bron == bron)
        bestaand = conn.execute(select(dagtellingen).where(*sleutel)).mappings().first()
        if bestaand is None:
            conn.execute(insert(dagtellingen).values(datum=datum, bron=bron, **telling))
        else:  # bijvoorbeeld een late reservering voor een oude dag: optellen, niet vervangen
            conn.execute(update(dagtellingen).where(*sleutel).values(
                **{kolom: bestaand[kolom] + waarde for kolom, waarde in telling.items()}))
    return len(tellingen)

def _verwijder_ouder_dan(conn, grens):
    """
    Verwijdert reserveringen (en hun tafeltoewijzingen) en de tafels buiten gebruik met een datum
    voor `grens`. Eerst gaan de aantallen naar dagtellingen, zodat de cijfers blijven.
    """
    _bewaar_dagtellingen(conn, grens)
    oude_ids = select(reserveringen.c.id).where(reserveringen.c.datum < grens)
    conn.execute(delete(tafeltoewijzingen).where(tafeltoewijzingen.c.reservering_id.in_(oude_ids)))
    conn.execute(delete(reserveringen).where(reserveringen.c.datum < grens))
    conn.execute(delete(tafels_buiten_gebruik).where(tafels_buiten_gebruik.c.datum < grens))

def wis_allergieen_voor(conn, datum):
    """
    Wist de allergieen van reserveringen met een datum voor `datum` ('YYYY-MM-DD'): na het bezoek zijn
    ze niet meer nodig. De rest van de reservering blijft tot de gewone bewaartermijn. Geeft het aantal terug.
    """
    voorwaarde = (reserveringen.c.datum < datum, reserveringen.c.allergieen.is_not(None))
    with conn.begin():
        aantal = conn.execute(select(func.count()).select_from(reserveringen).where(*voorwaarde)).scalar()
        if aantal:
            conn.execute(update(reserveringen).where(*voorwaarde).values(allergieen=None))
    return aantal

def schonen_oude_reserveringen():
    conn = get_db()
    grens = _retentiegrens()
    with conn.begin():
        _verwijder_ouder_dan(conn, grens)
    wis_allergieen_voor(conn, date.today().isoformat())

def tel_of_schoon_oude_reserveringen(conn, uitvoeren):
    """Telt reserveringen buiten de bewaartermijn en verwijdert ze alleen als `uitvoeren` True is."""
    grens = _retentiegrens()
    with conn.begin():
        aantal = conn.execute(
            select(func.count()).select_from(reserveringen).where(reserveringen.c.datum < grens)
        ).scalar()
        if uitvoeren and aantal:
            _verwijder_ouder_dan(conn, grens)
    return aantal

def te_herinneren(conn, datum, aangemaakt_voor):
    """
    Reserveringen op `datum` die nog een herinneringsmail moeten krijgen: status verwacht, met e-mailadres,
    nog niet herinnerd en aangemaakt voor `aangemaakt_voor` (UTC zonder tijdzone, zoals aangemaakt_op).
    Wie pas vandaag reserveerde, heeft net de bevestiging gehad en krijgt geen herinnering.
    """
    query = select(reserveringen).where(
        reserveringen.c.datum == datum,
        reserveringen.c.status == 'verwacht',
        reserveringen.c.email != '',
        reserveringen.c.herinnering_verstuurd.is_(None),
        or_(reserveringen.c.aangemaakt_op.is_(None), reserveringen.c.aangemaakt_op < aangemaakt_voor),
    ).order_by(reserveringen.c.tijd.asc(), reserveringen.c.id.asc())
    with conn.begin():
        return conn.execute(query).mappings().all()

def claim_herinnering(conn, reservering_id):
    """
    Legt de herinnering vast voordat de mail weggaat, zodat twee gelijktijdige runs niet allebei mailen.
    True als deze run de reservering heeft; mislukt de mail, dan zet herinnering_terugzetten hem terug.
    """
    with conn.begin():
        resultaat = conn.execute(
            update(reserveringen)
            .where(reserveringen.c.id == reservering_id, reserveringen.c.herinnering_verstuurd.is_(None))
            .values(herinnering_verstuurd=func.current_timestamp())
        )
    return resultaat.rowcount == 1

def herinnering_terugzetten(conn, reservering_id):
    with conn.begin():
        conn.execute(update(reserveringen).where(reserveringen.c.id == reservering_id).values(herinnering_verstuurd=None))

def zet_taal(conn, gebruiker_id, taal):
    """De taal van de personeelspagina's voor dit account."""
    with conn.begin():
        conn.execute(update(personeel).where(personeel.c.id == gebruiker_id).values(taal=taal))

def maak_gebruiker(conn, gebruikersnaam, wachtwoord, rol='medewerker'):
    """
    Maakt een personeelsaccount aan. Geeft False terug (zonder iets te wijzigen) als de naam al bestaat;
    hoofdletters tellen daarbij niet mee, zodat 'Anna' en 'anna' niet naast elkaar kunnen bestaan.
    """
    if rol not in ROLLEN:
        raise ValueError(f"Onbekende rol: {rol}")
    with conn.begin():
        bestaat = conn.execute(
            select(personeel.c.id).where(func.lower(personeel.c.gebruikersnaam) == gebruikersnaam.lower())
        ).first()
        if bestaat:
            return False
        conn.execute(
            insert(personeel).values(
                gebruikersnaam=gebruikersnaam, wachtwoord_hash=generate_password_hash(wachtwoord), rol=rol
            )
        )
    return True

class LaatsteBeheerderFout(Exception):
    """Dit account is de laatste actieve beheerder; uitzetten laat niemand over om accounts te beheren."""
    bericht = "Er moet minstens één actieve beheerder overblijven."

def haal_alle_personeel(conn):
    with conn.begin():
        return conn.execute(
            select(personeel).order_by(func.lower(personeel.c.gebruikersnaam))
        ).mappings().all()

def haal_gebruiker_op_id(conn, gebruiker_id):
    with conn.begin():
        return conn.execute(select(personeel).where(personeel.c.id == gebruiker_id)).mappings().first()

def zet_actief(conn, gebruiker_id, actief):
    """
    Zet een account aan of uit. Geeft False terug als het account niet bestaat.
    Gooit LaatsteBeheerderFout als dit de enige actieve beheerder is en hij uit moet.
    """
    with conn.begin():
        rij = conn.execute(select(personeel).where(personeel.c.id == gebruiker_id)).mappings().first()
        if rij is None:
            return False
        if not actief and rij['rol'] == 'beheerder' and rij['actief']:
            anderen = conn.execute(
                select(func.count()).select_from(personeel).where(
                    personeel.c.rol == 'beheerder', personeel.c.actief == true(), personeel.c.id != gebruiker_id
                )
            ).scalar()
            if not anderen:
                raise LaatsteBeheerderFout()
        conn.execute(update(personeel).where(personeel.c.id == gebruiker_id).values(actief=bool(actief)))
    return True

def zet_wachtwoord(conn, gebruiker_id, wachtwoord):
    """Vervangt het wachtwoord van een account. Geeft False terug als het account niet bestaat."""
    with conn.begin():
        resultaat = conn.execute(
            update(personeel).where(personeel.c.id == gebruiker_id)
            .values(wachtwoord_hash=generate_password_hash(wachtwoord))
        )
    return resultaat.rowcount > 0

class ProductieVlagVereist(Exception):
    """Het commando richt zich op een niet-SQLite database en `--productie` ontbreekt."""

def controleer_dialect(dialect_naam, productie):
    """Guard op databasetype (niet op hostnaam): alleen SQLite mag zonder expliciete --productie."""
    if dialect_naam != 'sqlite' and not productie:
        raise ProductieVlagVereist(
            "Dit commando richt zich op een niet-SQLite database. Voeg --productie toe als dat bewust is."
        )

def dialect_uit_config(app):
    """Leest alleen de backend-naam uit DATABASE_URL; maakt geen verbinding en laadt geen driver."""
    return make_url(app.config['DATABASE_URL']).get_backend_name()

def init_db():
    conn = get_db()
    metadata.create_all(conn)
    conn.commit()  # create_all op een Connection begint impliciet een transactie; die sluiten we hier af
    with conn.begin():
        admin_bestaat = conn.execute(
            select(personeel.c.id).where(personeel.c.gebruikersnaam == 'admin')
        ).first()
        if not admin_bestaat:
            initial_pw = current_app.config['ADMIN_INITIAL_PASSWORD']
            if not initial_pw:
                raise RuntimeError("Configureer ADMIN_INITIAL_PASSWORD voordat de admin-gebruiker wordt aangemaakt.")
            conn.execute(
                insert(personeel).values(
                    gebruikersnaam='admin', wachtwoord_hash=generate_password_hash(initial_pw), rol='beheerder'
                )
            )
    schonen_oude_reserveringen()

