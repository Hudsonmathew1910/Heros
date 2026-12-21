"""Real photos and videos, recipes, food, distances, jobs and Todoist, without the real services."""

from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from django.test import SimpleTestCase

from backend import connectors, media_router
from backend.connectors import CONNECTORS
from backend.media_router import Made, MediaError
from backend.search_router import get_search_queries
from backend.test_media import ASK, answer, picture
from backend.toolbox import Toolbox

MP4 = b"\0\0\0\x18ftypmp42" + b"0" * 50
KEY = {"pexels": "secret"}


def video(name, seconds=9, *files):
    return {"duration": seconds, "url": f"https://www.pexels.com/video/{name}", "user": {"name": "Ann", "url": "https://www.pexels.com/@ann"},
            "video_files": [{"file_type": "video/mp4", "width": w, "height": h, "link": link} for w, h, link in files]}


def download(content, length=None):
    r = answer(content=content)
    r.__enter__.return_value = r
    r.headers = {"Content-Length": str(length or len(content))}
    r.iter_content.return_value = [content]
    return r


class FoundMediaTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_a_photo_without_an_account(self):
        def found(i, **more):
            return {"id": i, "license": "by", "license_version": "2.0", "source": "flickr", "foreign_landing_url": "https://flickr.com/1",
                    "creator": "Eve](https://evil.com) *x*", "creator_url": "javascript:alert(1)", **more}
        with patch(ASK, side_effect=[answer(body={"results": [found("a")]}), answer(content=picture())]) as ask:
            made = media_router.make("photo", "red fox", {})
        self.assertEqual(media_router.media_type(made.files[0][1]), "image/jpeg")
        self.assertTrue(all(c.args[1].startswith("https://api.openverse.org/") for c in ask.call_args_list))
        self.assertEqual(made.credit, "*Photo by Eve https://evil.com x on [flickr](https://flickr.com/1), CC BY 2.0*")
        # one that is gone is skipped; when there is none, Pexels is offered
        with patch(ASK, side_effect=[answer(body={"results": [found("a"), found("b")]}), answer(404), answer(content=picture())]):
            self.assertTrue(media_router.make("photo", "red fox", {}).files)
        cache.clear()
        with patch(ASK, return_value=answer(body={"results": []})), self.assertRaisesMessage(MediaError, "no free photo of this") as e:
            media_router.make("photo", "zzz", {})
        self.assertEqual(e.exception.connect, ("pexels",))

    def test_a_photo_with_pexels(self):
        found = {"photos": [{"src": {"large2x": "https://images.pexels.com/1.jpg"}, "url": "https://www.pexels.com/photo/1", "photographer": "Ann",
                             "photographer_url": "https://www.pexels.com/@ann"}]}
        with patch(ASK, side_effect=[answer(body=found), answer(content=picture())]) as ask:
            made = media_router.make("photo", "fox", KEY)
        self.assertEqual(made.credit, "*Photo by [Ann](https://www.pexels.com/@ann) on [Pexels](https://www.pexels.com/photo/1)*")
        self.assertEqual(ask.call_args_list[0].kwargs["headers"], {"Authorization": "secret"})
        self.assertEqual(ask.call_args_list[1].kwargs["headers"], {})                    # the key is not sent to the file server
        # when Pexels is busy, the photo still comes from Openverse
        with patch(ASK, side_effect=[answer(429), answer(body={"results": [{"id": "a", "license": "cc0"}]}), answer(content=picture())]):
            self.assertIn("CC0", media_router.make("photo", "fox", KEY).credit)

    def test_a_video_that_is_small_enough(self):
        big, small = "https://videos.pexels.com/hd.mp4", "https://videos.pexels.com/sd.mp4"
        found = answer(body={"videos": [video("sea", 9, (1280, 720, big), (640, 360, small), (320, 180, "https://x/tiny"))]})
        with patch(ASK, side_effect=[found, download(MP4, 50_000_000), download(MP4)]) as ask:
            made = media_router.make("footage", "sea", KEY)
        self.assertEqual([c.args[1] for c in ask.call_args_list[1:]], [big, small])
        self.assertEqual(made.files, [("", MP4)])
        self.assertIn("9 seconds", made.note)
        with patch(ASK, side_effect=[found, download(MP4, 50_000_000), download(MP4, 50_000_000)]), self.assertRaisesMessage(MediaError, "too big"):
            media_router.make("footage", "sea", KEY)

    def test_limits_and_keys(self):
        with self.assertRaisesMessage(MediaError, "Pexels account") as e:
            media_router.make("footage", "sea", {})
        self.assertEqual(e.exception.connect, ("pexels",))
        for status, text in ((429, "200 searches an hour"), (401, "refused your key")):
            with patch(ASK, return_value=answer(status)), self.assertRaisesMessage(MediaError, text):
                media_router.make("footage", "sea", KEY)

    def test_in_the_chat(self):
        keys = {**KEY, "wavespeed": "w"}
        for name, line, asked, want in (
                ("pexels", "video: sea", "x", ("footage", "sea")), ("pexels", "footage: sea", "x", ("footage", "sea")), ("pexels", "photo: fox", "x", ("photo", "fox")),
                ("pexels", "sea", "a video of the sea", ("footage", "sea")), ("pexels", "sea", "the sea", ("photo", "sea")), ("photo", "Taj Mahal", "x", ("photo", "Taj Mahal")),
                ("image", "photo: a cat", "x", ("image", "a cat")), ("wavespeed", "a cat", "a photo of a cat", ("image", "a cat"))):
            make = MagicMock(return_value=Made([("", b"x")], credit="*Photo by Ann*"))
            tools = Toolbox(connectors=True, make=make, tokens=keys, forced=[name], user_text=asked)
            self.assertEqual(tools.ask_back(), "")
            tools.run([f"@{name} {line}"])
            self.assertEqual(make.call_args.args[:2], want, line)
            self.assertEqual(tools.papers, ["*Photo by Ann*"])
        self.assertEqual((tools.steps[0]["kind"], Toolbox(connectors=True, make=MagicMock(), forced=["photo"], user_text="a fox").ask_back()), ("picture", ""))
        self.assertEqual(get_search_queries("@photo red fox"), ["@photo red fox"])
        tools = Toolbox(connectors=True, make=MagicMock(return_value=Made([("", b"x")])))
        tools.run(["@photo red fox"])
        self.assertEqual((tools.steps[0]["made"], tools.steps[0]["kind"]), ("Found a photo", "studio"))
        self.assertIn("found this real photo", tools._drawn[0])


class LookupTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def look(self, name, text, *found, token=None):
        with patch("backend.connectors._get", side_effect=list(found)) as self.get:
            return CONNECTORS[name].lookup(text, token)

    def test_recipes(self):
        dal = {"idMeal": "1", "strMeal": "Dal", "strArea": "India", "strIngredient1": "Lentils", "strMeasure1": "1 cup", "strIngredient2": "", "strInstructions": "Boil."}
        (title, url, text), = self.look("recipes", "dal", {"meals": [dal]})
        self.assertIn("1 cup Lentils\nSteps: Boil.", text)
        rows = [{"idMeal": str(i), "strMeal": f"Dish {i}"} for i in range(5)]
        found = self.look("recipes", "with paneer", {"meals": rows}, {"meals": [dal]}, {"meals": [dal]}, {"meals": None})
        self.assertEqual((len(found), found[-1][2]), (3, "Dish 3, Dish 4"))
        self.assertEqual(self.look("recipes", "xyz", {"meals": None}), [])

    def test_food(self):
        butter = {"code": "1", "product_name": "Amul Butter", "brands": ["xx:Amul"], "nutriscore_grade": "e", "nutriments": {"energy-kcal_100g": 722.0, "sugars_100g": 0}}
        other = {"code": "2", "product_name": "Cake", "brands": ["xx:Zed"], "nutriments": {}}
        (title, url, text), = self.look("food", "amul butter", {"hits": [other, butter]})
        self.assertIn("Nutri-Score: E\nIn 100 g or 100 ml: energy 722 kcal, sugar 0 g", text)
        self.assertEqual(self.look("food", "amul butter", requests.ConnectTimeout(), {"hits": [butter]})[0][0], "Amul Butter")
        self.assertEqual(self.look("food", "12345678", {"product": butter})[0][0], "Amul Butter")

    def test_distance(self):
        def place(name):
            return {"name": name, "country": "India", "latitude": 1, "longitude": 2} if name != "Nowhere" else None
        way = {"routes": [{"distance": 414_000, "duration": 26_000, "legs": [{"distance": 5_500, "duration": 900}, {"distance": 131_000, "duration": 8_340}]}]}
        with patch("backend.connectors._find_place", side_effect=place):
            (title, _, text), = self.look("route", "from Madurai to Kochi to Munnar?", way)
            self.assertIn("Madurai, India to Kochi, India: 5.5 km, about 15 min by car\nKochi, India to Munnar, India: 131 km, about 2 h 19 min", text)
            self.assertIn("Together: 414 km", text)
            self.assertEqual(self.look("route", "Madurai to Nowhere"), [])
            self.assertEqual(self.look("route", "Madurai"), [])

    def test_jobs(self):
        def job(title, *countries):
            return {"title": title, "companyName": "Z", "guid": "https://h/1", "locationRestrictions": list(countries), "minSalary": 100000, "currency": "USD", "pubDate": 1797094378}
        found = self.look("jobs", "python in India", {"jobs": [job("A", "India"), job("B", "Canada"), job("C")]})
        self.assertEqual([t for t, _, _ in found], ["A at Z", "C at Z"])
        self.assertEqual((self.get.call_args.kwargs["q"], self.get.call_args.kwargs["country"]), ("python", "India"))
        self.assertIn("USD 100,000 to 100,000", found[0][2])

    def test_todoist(self):
        task = {"content": "Pay rent", "project_id": "p", "priority": 4, "due": {"date": "2026-12-21", "string": "every month"}}
        for text, query in (("today", "today | overdue"), ("week tasks", "7 days | overdue"), ("rent & (x)", "search: rent x"), ("all", None)):
            (_, _, told), = self.look("todoist", text, {"results": [task]}, {"results": [{"id": "p", "name": "Home"}]}, token="t")
            self.assertEqual(self.get.call_args_list[0].kwargs.get("query"), query)
        self.assertIn("- Pay rent | due 2026-12-21 (every month) | Home | priority 1 of 4", told)
        self.assertRaises(connectors.NeedsToken, self.look, "todoist", "today")
