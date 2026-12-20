"""Guests who open Zuno or the Platform are told to sign in, instead of landing on the home page without a word."""
from django.test import TestCase
from django.urls import reverse


class GuestRedirectTests(TestCase):
    def test_the_home_page_is_told_which_page_was_asked_for(self):
        self.assertRedirects(self.client.get("/zuno/"), "/?login=zuno")
        self.assertRedirects(self.client.get(reverse("platform")), "/?login=platform")

    def test_the_home_page_shows_the_guest_limit(self):
        self.assertContains(self.client.get("/"), "5 free messages")
