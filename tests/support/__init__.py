"""The shared test helpers every suite imports from one place.

``chatdrive`` drives the chat program for one trial, ``chatcheck`` is the
stand-in check before the real runs, ``pageclient`` speaks the page API as
a person does, and ``books`` makes throwaway books and table pictures.
Import the module needed (``from tests.support import chatdrive``); this
package imports none itself, so a suite that needs one helper never pays
for the others.
"""
