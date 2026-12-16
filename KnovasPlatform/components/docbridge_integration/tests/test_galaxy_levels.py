"""BB-01: the star view names its level (galaxy, type, entity), leads back, and shrinks into the map of «Link».

Boots the page's scripts against the stub DOM of test_galaxy_search.py; skips when node is not installed.
"""
from test_experiments_frontend import TEMPLATES, needs_node
from test_galaxy_search import _boot

_LEVELS = """
const id = (name) => document.getElementById(name);
const click = (name) => id(name).dispatchEvent(new Event('click'));
const at = () => ({ galaxy: id('galaxyUp').getAttribute('aria-current') === 'location',
                    type: id('galaxySystemUp').hidden ? null : id('galaxySystemUp').textContent,
                    here: id('galaxyBreadcrumbCurrent').hidden ? null : id('galaxyBreadcrumbCurrent').textContent });
const G = window.cortexGalaxy;
"""


@needs_node
def test_into_a_type_and_back_to_the_galaxy():
    inside, back = _boot(_LEVELS + """
      G.open('Mandate'); const inside = at();
      click('galaxyUp'); out([inside, at()]);
    """)
    assert inside["galaxy"] is False and inside["type"] is None and inside["here"].startswith("Mandate")
    assert back == {"galaxy": True, "type": None, "here": None}


@needs_node
def test_a_result_view_leads_back_to_the_star_view():
    went = _boot(_LEVELS + """
      let went = null; window.location.assign = (url) => { went = url; };
      click('galaxyUp'); out(went);
    """, search="?version=3")
    assert went == "/ontology"


@needs_node
def test_the_shell_hears_which_type_is_open():
    heard = _boot("""
      const G = window.cortexGalaxy, heard = [];
      G.onLevel = (label) => heard.push(label);
      G.open('Mandate'); G.fit(); out(heard);
    """)
    assert heard[0] == "Mandate" and heard[-1] == ""


@needs_node
def test_for_one_person_only_their_entries_are_listed():
    mine, everything = _boot("""
      const G = window.cortexGalaxy, hint = () => document.getElementById('galaxyEntityFields').children[0].textContent;
      G.setPerson({ Mandate: ['Familie Baumann · Nachlass'] }); G.open('Mandate'); const mine = hint();
      G.setPerson(null); G.open('Mandate'); out([mine, hint()]);
    """)
    assert mine == "1 Eintrag" and everything == "8 Einträge"


@needs_node
def test_a_schema_holds_only_its_types_and_leaves_an_open_type():
    heard = _boot("""
      const G = window.cortexGalaxy, heard = []; G.onLevel = (l) => heard.push(l);
      G.open('Mandate'); G.setTypes([]); const n = heard.length; G.setTypes([]); G.setTypes(null); out([heard[0], heard[n - 1]]);
    """)
    assert heard == ["Mandate", ""]


@needs_node
def test_a_schema_is_a_class_and_a_person_an_object_of_it():
    got = _boot("""
      const G = window.cortexGalaxy, title = () => document.getElementById('galaxyEntityTitle').textContent;
      const nodes = (l) => G.systems.find((s) => s.label === l).entityNodes.map((n) => n.label), heard = []; G.onLevel = (l) => heard.push(l);
      const model = { name: 'Client', dimensions: [{ name: 'Stammdaten', fields: [['Jahrgang', 'Zahl'], ['Sprache', 'Text']] },
                                                   { name: 'Diagnosen', many: true, fields: [['Code', 'Code']] }] };
      G.setModel(model); const asClass = [G.systems.map((s) => s.label), nodes('Stammdaten'), nodes('Diagnosen')]; G.open('Stammdaten');
      G.setModel(model, { name: 'Miriam K.', values: { Stammdaten: { Jahrgang: '1988' }, Diagnosen: [{ title: 'F32.1', Code: 'F32.1' }] } });
      out([asClass, G.systems[0].shown, nodes('Stammdaten'), nodes('Diagnosen'), heard[heard.length - 1], title()]);
    """)
    assert got[0] == [["Client", "Stammdaten", "Diagnosen"], ["Jahrgang", "Sprache"], ["Code"]]
    assert got[1:4] == ["Miriam K.", ["Jahrgang: 1988", "Sprache: —"], ["F32.1"]]
    assert got[4:] == ["Stammdaten", "Stammdaten"]                      # the open dimension stays open


@needs_node
def test_link_shows_the_whole_galaxy_and_brain_gives_the_controls_back():
    on, off = _boot("""
      const root = document.documentElement = { classList: document.body.classList };
      const G = window.cortexGalaxy, map = () => root.classList.contains('in-map');
      const galaxy = () => document.getElementById('galaxyUp').getAttribute('aria-current') === 'location';
      G.open('Mandate'); G.setMap(true); const on = [map(), galaxy()];
      G.setMap(false); out([on, [map(), galaxy()]]);
    """)
    assert on == [True, True] and off == [False, True]


def test_the_page_opens_on_the_galaxy_and_the_old_switch_and_samples_are_not_shown():
    html = (TEMPLATES / "ontology.html").read_text(encoding="utf-8")
    assert '<button type="button" id="galaxyUp" aria-current="location">Galaxie</button>' in html
    assert 'id="galaxyVersions" aria-label="Suchansicht" hidden>' in html
    assert 'id="galaxyExamples" aria-label="Beispielsuchen" hidden>' in html
