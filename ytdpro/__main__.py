import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()  # see run.py
    from .app import main

    raise SystemExit(main())
