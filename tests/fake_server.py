"""Offline stand-in for the assessment server (website + CRM API) used by the tests.
Scenarios mirror patterns seen in the real sandbox: renames, wrong parents, a billing-locked
CHOW, duplicates, a community linked only from the homepage, a name collision in another state."""
import itertools

from flask import Flask, jsonify, request

BSL, HC, CT, JP, MH = "P_BSL", "P_HC", "P_CT", "P_JP", "P_MH"


def acct(id, name, parent, street, city, state, zip, care, rev=0, ar=0, status="Active"):
    return {"id": id, "name": name, "parent_id": parent, "billing_street": street, "billing_city": city,
            "billing_state": state, "billing_zip": zip, "care_type": care, "phone": "", "status": status,
            "note": None, "lifetime_revenue": rev, "outstanding_ar": ar, "chow_current_account": None,
            "duplicate_of_account": None}


def seed():
    parents = [acct(p, n, None, None, None, None, None, None) for p, n in [
        (BSL, "Bellhaven Senior Living (Parent Account)"), (HC, "Harborview Care Group (Parent Account)"),
        (CT, "Cedar Trail Communities (Parent Account)"), (JP, "Juniper Point Healthcare (Parent Account)"),
        (MH, "Millstone Health Partners")]]
    return {a["id"]: a for a in parents + [
        acct("A_MAPLE", "Bellhaven of Maplewood", BSL, "210 Orchard Ln", "Maplewood", "OH", "44280", "Assisted Living"),
        acct("A_MAPLE_SE", "Maplewood Senior Care Center", None, "99 Elm St", "Maplewood", "OH", "44280", "Skilled Nursing"),
        acct("A_DAYTON", "Arbors at Bellhaven Dayton", BSL, "5 River Rd", "Dayton", "OH", "45402", "Memory Care"),
        acct("A_OWO1", "Bellhaven of Owosso", BSL, "1120 W Main St", "Owosso", "MI", "48867", "Assisted Living"),
        acct("A_OWO2", "Bellhaven of Owosso", BSL, "1120 West Main Street", "Owosso", "MI", "48867", "Assisted Living", rev=50000),
        acct("A_LIMA", "Bellhaven Crossings of Lima", HC, "300 Elm St", "Lima", "OH", "45801", "Assisted Living", rev=120000, ar=4000),
        acct("A_MARI", "Bellhaven of Marietta", CT, "12 Front St", "Marietta", "OH", "45750", "Skilled Nursing", rev=90000, ar=0),
        acct("A_FIND", "Bellhaven Meadows of Findlay", None, "1800 N Blanchard St", "Findlay", "OH", "45840", "Assisted Living"),
        acct("A_UNION", "Union Square Senior Living", JP, "77 Market St", "New Albany", "OH", "43054", "Assisted Living"),
        acct("A_AMB", "Amberly Manor", JP, "1 Pikes Peak Ave", "Colorado Springs", "CO", "80903", "Assisted Living"),
        acct("A_ERIE_B", "Bellhaven Shores of Erie", BSL, "400 Bay Dr", "Erie", "PA", "16507", "Assisted Living"),
        acct("A_ERIE_H", "Harborview Shores of Erie", HC, "400 Bay Drive", "Erie", "PA", "16507", "Assisted Living", rev=70000, ar=1500),
        acct("A_SAND_B", "Bellhaven of Sandusky", BSL, "8 Lake Ave", "Sandusky", "OH", "44870", "Skilled Nursing"),
        acct("A_SAND_M", "Millstone Care of Sandusky", MH, "8 Lake Avenue", "Sandusky", "OH", "44870", "Skilled Nursing"),
        acct("A_COLD", "Bellhaven of Coldwater", BSL, "3 Pine St", "Coldwater", "MI", "49036", "Assisted Living"),
        acct("A_PORT", "Sunny Acres Retirement Home", BSL, "9 Old Rd", "Portage", "MI", "49002", "Memory Care"),
        acct("A_CHES", "Chesterton Senior Commons", BSL, "650 Broadway", "Chesterton", "IN", "46304", "Skilled Nursing", status="Inactive"),
    ]}


SITE = [  # slug, name, street, city, state, zip, offerings, in_directory
    ("bellhaven-of-maplewood", "Bellhaven of Maplewood", "210 Orchard Lane", "Maplewood", "OH", "44280", ["Assisted Living"], True),
    ("the-arbors-at-bellhaven-dayton", "The Arbors at Bellhaven - Dayton", "5 River Road", "Dayton", "OH", "45402", ["Memory Support"], True),
    ("bellhaven-of-owosso", "Bellhaven of Owosso", "1120 W Main St", "Owosso", "MI", "48867", ["Assisted Living"], True),
    ("bellhaven-crossings-of-lima", "Bellhaven Crossings of Lima", "300 Elm St", "Lima", "OH", "45801", ["Assisted Living"], True),
    ("bellhaven-of-marietta", "Bellhaven of Marietta", "12 Front St", "Marietta", "OH", "45750", ["Short-Term Rehabilitation & Nursing"], True),
    ("bellhaven-meadows-of-findlay", "Bellhaven Meadows of Findlay", "1800 N Blanchard St", "Findlay", "OH", "45840", ["Assisted Living", "Memory Support"], False),
    ("bellhaven-at-union-square", "Bellhaven at Union Square", "77 Market St", "New Albany", "OH", "43054", ["Assisted Living"], True),
    ("amberly-manor", "Amberly Manor", "15 Aurora St", "Hudson", "OH", "44236", ["Assisted Living"], True),
    ("bellhaven-shores-of-erie", "Bellhaven Shores of Erie", "400 Bay Dr", "Erie", "PA", "16507", ["Assisted Living", "Memory Support"], True),
    ("bellhaven-of-batavia", "Bellhaven of Batavia", "2 Main St", "Batavia", "OH", "45103", ["Short-Term Rehabilitation & Nursing"], True),
    ("bellhaven-willow-creek", "Bellhaven Willow Creek", "100 Creek Ln", "Portage", "MI", "49002", ["Memory Support"], True),
    ("bellhaven-of-chesterton", "Bellhaven of Chesterton", "650 Broadway", "Chesterton", "IN", "46304", ["Short-Term Rehabilitation & Nursing"], True),
]


def make_app():
    app = Flask(__name__)
    db = seed()
    ids = itertools.count(1)

    def page(body, title=""):
        return f"<html><head><title>{title}</title></head><body><header><a href='/'>Bellhaven</a>" \
               f"<nav><a href='/communities'>Our Communities</a><a href='/about'>About Us</a></nav></header>" \
               f"<main>{body}</main><footer>Corporate Office: 400 Bellhaven Way, Columbus, OH</footer></body></html>"

    @app.get("/")
    def home():
        return page("<h1>Welcome</h1><a href='/communities/bellhaven-meadows-of-findlay'>Bellhaven Meadows of Findlay</a>")

    @app.get("/about")
    def about():
        return page("<h1>About</h1>")

    @app.get("/communities")
    def directory():
        listed = [s for s in SITE if s[7]]
        n, per = int(request.args.get("page", 1)), 4
        chunk = listed[(n - 1) * per: n * per]
        pages = (len(listed) + per - 1) // per
        rows = "".join(f"<li><a href='/communities/{s[0]}'>{s[1]}</a> {s[3]}, {s[4]}</li>" for s in chunk)
        nxt = f"<a href='/communities?page={n + 1}'>Next →</a>" if n < pages else ""
        return page(f"<p>Page {n} of {pages} · {len(listed)} communities listed</p><ul>{rows}</ul>{nxt}")

    @app.get("/communities/<slug>")
    def detail(slug):
        s = next(x for x in SITE if x[0] == slug)
        care = "".join(f"<li>{o}</li>" for o in s[6])
        return page(f"<h1>{s[1]}</h1><dl><dt>Address</dt><dd>{s[2]}<br>{s[3]}, {s[4]} {s[5]}</dd>"
                    f"<dt>Care Offerings</dt><dd><ul>{care}</ul></dd><dt>Administrator</dt><dd>Pat Lee</dd>"
                    f"<dt>Phone</dt><dd>(614) 555-0100</dd></dl><a href='/communities'>Back to all communities</a>", s[1])

    @app.get("/api/v1/accounts")
    def list_accounts():
        rows = list(db.values())
        if request.args.get("zip"):
            rows = [r for r in rows if (r["billing_zip"] or "") == request.args["zip"]]
        n, size = int(request.args.get("page", 1)), int(request.args.get("page_size", 50))
        return jsonify({"items": rows[(n - 1) * size: n * size], "total": len(rows), "page": n})

    @app.get("/api/v1/accounts/<id>")
    def get_account(id):
        return jsonify(db[id])

    @app.patch("/api/v1/accounts/<id>")
    def patch(id):
        db[id].update(request.json)
        return jsonify(db[id])

    @app.post("/api/v1/accounts")
    def create():
        new = acct(f"NEW{next(ids)}", "", None, None, None, None, None, None)
        new.update(request.json)
        db[new["id"]] = new
        return jsonify(new), 201

    @app.get("/api/v1/contacts")
    def contacts():
        return jsonify({"items": []})

    app.db = db
    return app
