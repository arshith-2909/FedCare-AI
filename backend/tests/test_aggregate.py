from pathlib import Path

import pandas as pd
from sklearn.datasets import make_classification

from app.core import settings
from app.services.fl_service import aggregate_fedavg, run_local_training


def _write_dataset(path: Path, rows: int, seed: int):
    x, y = make_classification(
        n_samples=rows,
        n_features=8,
        n_informative=6,
        n_redundant=2,
        n_classes=2,
        random_state=seed,
    )
    columns = [f"feature_{i}" for i in range(8)]
    df = pd.DataFrame(x, columns=columns)
    df["Outcome"] = y
    df.to_csv(path, index=False)


def test_fedavg_aggregation_creates_global_model(tmp_path):
    original_models_dir = settings.MODELS_DIR
    settings.MODELS_DIR = str(tmp_path / "saved_models")

    try:
        server_id = 101
        h1_file = tmp_path / "h1.csv"
        h2_file = tmp_path / "h2.csv"

        _write_dataset(h1_file, rows=120, seed=42)
        _write_dataset(h2_file, rows=130, seed=99)

        run_local_training(
            hospital_id=1,
            server_id=server_id,
            file_path=str(h1_file),
            target_column="Outcome",
        )
        run_local_training(
            hospital_id=2,
            server_id=server_id,
            file_path=str(h2_file),
            target_column="Outcome",
        )

        _, metrics = aggregate_fedavg(
            server_id=server_id,
            hospital_data=[
                {
                    "hospital_id": 1,
                    "file_path": str(h1_file),
                    "target_column": "Outcome",
                },
                {
                    "hospital_id": 2,
                    "file_path": str(h2_file),
                    "target_column": "Outcome",
                },
            ],
            round_num=1,
        )

        assert metrics["samples"] > 0
        assert 0.0 <= metrics["accuracy"] <= 1.0
        assert 0.0 <= metrics["f1"] <= 1.0

        global_model_path = Path(settings.MODELS_DIR) / f"server_{server_id}" / "global_model.pkl"
        assert global_model_path.exists()
    finally:
        settings.MODELS_DIR = original_models_dir
