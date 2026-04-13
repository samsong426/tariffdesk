"""
PyInstaller entry point for TariffDesk.
Run directly with: python run.py
Or via the packaged app after building with: python build.py
"""
from app.main import main

if __name__ == "__main__":
    main()
