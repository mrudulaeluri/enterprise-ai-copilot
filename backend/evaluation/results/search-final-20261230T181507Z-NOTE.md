# Note on search-final-20261230T181507Z.json

`"setting": 177` should be `"setting": "e5-base"`. The script wrote the number of questions that the
setting found under the same name, and that replaced the name. The number itself is right: e5-base
found 177 of 240, and `embedding_model` names the model.

The file stays as it was written. `evaluation/final_test.py` now uses the name `setting_name`.
