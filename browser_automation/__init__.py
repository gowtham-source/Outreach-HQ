"""
Browser Automation Package
==========================

Stealth browser automation for job applications and LinkedIn scraping.
"""

from .driver import StealthDriver
from .stealth_js import get_stealth_js

__all__ = ['StealthDriver', 'get_stealth_js']
