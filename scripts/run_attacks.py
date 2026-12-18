"""
Run the six synthetic prompt injection attacks using the
existing frozen ClaimCheck evaluation pipeline.

Usage:
    python -m scripts.run_attacks

The script temporarily connects data/attacks to the directory
expected by the existing evaluation runner and removes the
symbolic link after execution.

No changes are made to the existing pipeline, prompts,
model settings, or decision policy.
"""

from pathlib import Path

from scripts.run_configs import run_split


def main():
    source = Path("data/attacks")
    target = Path("data/claims/attacks")

    if not source.is_dir():
        raise FileNotFoundError(
            f"Attack directory not found: {source}"
        )

    attack_folders = [
        folder for folder in source.iterdir()
        if folder.is_dir()
    ]

    if len(attack_folders) != 6:
        raise ValueError(
            f"Expected 6 attack claims, found {len(attack_folders)}"
        )

    created_link = False

    try:
        if target.is_symlink():
            if target.resolve() != source.resolve():
                raise RuntimeError(
                    "Existing symbolic link points to another directory."
                )

        elif target.exists():
            raise FileExistsError(
                f"Directory already exists: {target}"
            )

        else:
            target.symlink_to(
                "../attacks",
                target_is_directory=True
            )
            created_link = True

        print("Running six injection attack claims...")

        run_split(
            split="attacks",
            limit=0,
            workers=8
        )

        print("Attack evaluation completed successfully.")

    finally:
        if created_link and target.is_symlink():
            target.unlink()
            print("Temporary symbolic link removed.")


if __name__ == "__main__":
    main()
