const $ = id => document.getElementById(id);

let current = null;
let foods = [];
let selectedImage = null;
// Weight chosen with "Update weight" (typed or taken from the live scale).
// It stays until the next new measurement arrives from the Pi or the page.
let manualWeight = null;
let lastResultJson = null;  // last /latest result already shown
let liveWeight = null;
let shownPhotoUrl = null;
let photoRequestedAt = null;  // TEMPORARY: for the "Take photo now" button
let photoStatusTs = null;     // TEMPORARY: last Pi status shown under that button

const PHOTO_SOURCES = {
  "pi-auto": "taken automatically by the scale",
  "pi-manual": "taken with the test button",
  "upload": "uploaded from this page"
};

function showScalePhoto(photo) {
  if (!photo || photo.url === shownPhotoUrl) return;
  shownPhotoUrl = photo.url;

  $("scalePhoto").src = photo.url;
  $("scalePhoto").hidden = false;
  $("identifyScalePhoto").hidden = false;
  $("identifyScaleStatus").textContent = "";

  const time = new Date(photo.ts * 1000).toLocaleTimeString();
  const parts = [time, PHOTO_SOURCES[photo.source] || photo.source];
  parts.push(photo.weight_g != null ? `logged ${photo.weight_g} g` : "nothing logged");
  if (photo.total_weight_g != null) parts.push(`scale total ${photo.total_weight_g} g`);
  $("scalePhotoInfo").textContent = parts.join(" · ");

  // Any new photo after pressing the test button counts as its answer.
  if (photoRequestedAt !== null) {
    photoRequestedAt = null;
    $("takePhoto").disabled = false;
    $("takePhotoStatus").textContent = "Photo received.";
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, options);

  if (!response.ok) {
    // FastAPI errors look like {"detail": "..."}; show just the message.
    const text = await response.text();
    let message = text;
    try { message = JSON.parse(text).detail || text; } catch (_) {}
    throw new Error(typeof message === "string" ? message : JSON.stringify(message));
  }

  return response.json();
}

function macroCards(n) {
  if (!n) return "";

  return [
    ["Calories", n.kcal, "kcal"],
    ["Protein", n.protein_g, "g"],
    ["Carbs", n.carbs_g, "g"],
    ["Fat", n.fat_g, "g"]
  ].map(([name, value, unit]) =>
    `<div class="macro">
       <b>${Number(value).toFixed(2)} ${unit}</b>
       <small>${name}</small>
     </div>`
  ).join("");
}

async function loadFoods() {
  foods = await api("/foods");

  // Ignore accidental empty database records.
  foods = foods.filter(f => f.class_name && f.display_name);

  $("foodSelect").innerHTML =
    '<option value="">Choose a food...</option>' +
    foods.map(f =>
      `<option value="${f.class_name}">
        ${f.display_name} (${f.state})
      </option>`
    ).join("");
}


// Weight used for the calories: typed/"Update weight" > the portion logged
// with the photo > the live scale weight (photo taken without a portion).
function effectiveWeight(result) {
  if (manualWeight !== null) return manualWeight;
  const logged = Number(result?.weight_g);
  if (logged > 0) return logged;
  return liveWeight !== null && liveWeight >= 5 ? liveWeight : null;
}

function nutritionFor(food, weight) {
  if (!food) return null;
  if (food.per_100g && weight > 0) {
    const f = weight / 100;
    const p = food.per_100g;
    return { kcal: p.kcal * f, protein_g: p.protein_g * f,
             carbs_g: p.carbs_g * f, fat_g: p.fat_g * f };
  }
  return food.nutrition || null;  // older results without per_100g
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

// Top guesses as buttons: "Banana (raw) · 87% · 105 kcal". Tap one to use it.
function renderGuesses(target, result, weight) {
  const predictions = result?.predictions || [];
  const chosen = result?.selected_class || predictions[0]?.class_name;
  target.innerHTML = predictions.map(p => {
    const n = nutritionFor(p, weight);
    const kcal = n
      ? `${Math.round(n.kcal)} kcal`
      : p.per_100g ? `${Math.round(p.per_100g.kcal)} kcal / 100 g` : "";
    return `<button class="guess${p.class_name === chosen ? " selected" : ""}"
                    data-class="${escapeHtml(p.class_name)}">
              <span>${escapeHtml(p.display_name)} (${escapeHtml(p.state)})
                · ${(p.confidence * 100).toFixed(0)}%</span>
              <b>${kcal}</b>
            </button>`;
  }).join("");
  target.querySelectorAll(".guess").forEach(button => {
    button.onclick = () => chooseFood(button.dataset.class);
  });
}

function displayResult(result) {
  current = result;
  const weight = effectiveWeight(result);

  $("weight").textContent = weight !== null ? weight.toFixed(1) : "—";

  // Portion = food added for this item; total = everything on the scale.
  const total = Number(result.total_weight_g);
  const logged = Number(result.weight_g);
  $("totalWeight").textContent =
    Number.isFinite(total) && total > 0 && logged > 0 && total !== logged
      ? `Added on top of other food. Scale total: ${total.toFixed(1)} g`
      : "";

  const predictions = result.predictions || [];
  const best = predictions[0];
  const selected = result.selected_food
    ? { ...result.selected_food,
        ...(predictions.find(p => p.class_name === result.selected_class) || {}) }
    : best;

  $("foodName").textContent = selected
    ? `${selected.display_name} (${selected.state})`
    : "No food recognised. Please select manually.";

  $("confidence").textContent = best
    ? `Recognition confidence: ${(best.confidence * 100).toFixed(1)}%`
    : "";

  if (selected && !(Number(result.weight_g) > 0) && manualWeight === null) {
    $("hint").textContent = weight === null
      ? "Photo has no weight yet: put the food on the scale or enter a weight to see calories."
      : "Calories use the live scale weight.";
  }

  $("nutrition").innerHTML = macroCards(weight !== null ? nutritionFor(selected, weight) : null);

  renderGuesses($("guesses"), result, weight);
  // Pi photos also show their guesses right under the photo.
  const fromScale = String(result.source || "").startsWith("pi");
  if (fromScale) renderGuesses($("scaleGuesses"), result, weight);
  else $("scaleGuesses").innerHTML = "";

  $("add").disabled = !(selected?.class_name || result.selected_class) || weight === null;

  const chosen = result.selected_class || best?.class_name;
  if (chosen) $("foodSelect").value = chosen;
}

// Pick a food (from a guess or the list) for the current weight.
async function chooseFood(className) {
  const weight = effectiveWeight(current);
  if (!(weight > 0)) {
    $("uploadStatus").textContent =
      "Set a weight first: put food on the scale or enter it manually.";
    return;
  }
  try {
    const result = await api("/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ class_name: className, weight_g: weight })
    });
    manualWeight = null;  // the weight is now stored in the result
    lastResultJson = JSON.stringify(result);
    displayResult(result);
    $("uploadStatus").textContent = "Food selected. Press \"Add to meal\".";
  } catch (error) {
    $("uploadStatus").textContent = error.message;
  }
}


async function loadMeal() {
  const meal = await api("/meal");

  $("mealItems").innerHTML = meal.items.map(item =>
    `<div class="mealrow">
       <span>
         ${item.display_name} (${item.state}) · ${item.weight_g} g
       </span>
       <button class="remove-button" data-item-id="${item.item_id}">
         Remove
       </button>
       <b>${item.kcal} kcal</b>
     </div>`
  ).join("") || '<p class="muted">No items added yet.</p>';

  $("totals").innerHTML = macroCards(meal.totals);

  document.querySelectorAll(".remove-button").forEach(button => {
    button.onclick = async () => {
      const itemId = button.dataset.itemId;

      if (!confirm("Remove this food from your meal?")) return;

      try {
        await api(`/meal/item/${itemId}`, {
          method: "DELETE"
        });

        await loadMeal();

        $("uploadStatus").textContent = "Food removed from your meal.";
      } catch (error) {
        $("uploadStatus").textContent = error.message;
      }
    };
  });
}


async function refresh() {
  try {
    const data = await api("/latest");

    $("status").textContent = "Connected";

    // Only redraw when the result actually changed (a new Pi photo, a food
    // selection...). Redrawing on every poll used to throw away the weight
    // set with "Update weight" and put the old Pi weight back.
    const resultJson = JSON.stringify(data.result);
    if (data.result && resultJson !== lastResultJson) {
      if (lastResultJson !== null) manualWeight = null;  // new measurement wins
      lastResultJson = resultJson;
      displayResult(data.result);
    }

    // TEMPORARY: show what the Pi says about the requested photo.
    const status = data.photo_status;
    if (photoRequestedAt !== null && status && status.ts !== photoStatusTs) {
      photoStatusTs = status.ts;
      $("takePhotoStatus").textContent = status.message;
      if (status.failed) {
        photoRequestedAt = null;
        $("takePhoto").disabled = false;
      }
    }

    showScalePhoto(data.photo);

    // TEMPORARY: give up waiting if the Pi never answered.
    if (photoRequestedAt !== null && Date.now() - photoRequestedAt > 30000) {
      photoRequestedAt = null;
      $("takePhoto").disabled = false;
      const pickedUp = status && !status.message.startsWith("Waiting");
      $("takePhotoStatus").textContent = pickedUp
        ? "The Pi took the request but no photo arrived. Look at the Pi terminal for the error."
        : "The Pi never picked up the request. Is pi_agent.py running and is the live weight connected?";
    }

  } catch (error) {
    $("status").textContent = "Backend unavailable";
  }
}
async function refreshLiveWeight() {
  try {
    const data = await api("/weight");

    if (data.connected && Number.isFinite(Number(data.weight))) {
      const previous = liveWeight;
      liveWeight = Number(data.weight);
      $("liveWeight").textContent = liveWeight.toFixed(1);
      // A photo without a logged portion follows the live scale weight.
      const result = lastResultJson && JSON.parse(lastResultJson);
      if (result && !(result.weight_g > 0) && manualWeight === null && previous !== liveWeight) {
        displayResult(result);
      }
      $("liveStatus").textContent = "Scale connected";
    } else {
      $("liveWeight").textContent = "—";
      $("liveStatus").textContent = "Waiting for scale";
      liveWeight = null;
    }
  } catch (error) {
    $("liveStatus").textContent = "Scale unavailable";
  }
}

// Open the phone camera or image gallery.
$("choosePhoto").onclick = () => {
  $("imageInput").click();
};

// Preview the selected image.
$("imageInput").onchange = event => {
  const file = event.target.files[0];

  if (!file) return;

  if (file.type && !file.type.startsWith("image/")) {
    $("uploadStatus").textContent = "Please choose an image file.";
    return;
  }

  selectedImage = file;

  $("imagePreview").src = URL.createObjectURL(file);
  $("fileName").textContent = file.name;
  $("previewArea").hidden = false;
  $("uploadStatus").textContent = "Image ready to upload.";
};

// Upload the picture and ask the backend to identify it.
$("identifyButton").onclick = async () => {
  if (!selectedImage) {
    $("uploadStatus").textContent = "Please choose a photo first.";
    return;
  }

  try {
    $("identifyButton").disabled = true;
    $("uploadStatus").textContent = "Identifying food...";

    // Get the latest weight from the scale.
    const weight = effectiveWeight(current);

    if (weight === undefined || weight <= 0) {
      throw new Error(
        "No valid weight found. Place food on the scale first."
      );
    }

    const formData = new FormData();
    formData.append("weight_g", weight);
    formData.append("image", selectedImage);

    const result = await api("/measurement", {
      method: "POST",
      body: formData
    });

    displayResult(result);

    $("uploadStatus").textContent =
      result.predictions?.length
        ? "Food identification completed."
        : "No prediction returned. You can select the food manually.";

    await loadMeal();

  } catch (error) {
    $("uploadStatus").textContent = error.message;
  } finally {
    $("identifyButton").disabled = false;
  }
};

// TEMPORARY test button: ask the Pi to take a photo now.
// Remove during the final cleanup (see the note in index.html).
$("takePhoto").onclick = async () => {
  try {
    $("takePhoto").disabled = true;
    await api("/photo/take", { method: "POST" });
    photoRequestedAt = Date.now();
    $("takePhotoStatus").textContent = "Asked the scale for a photo...";
  } catch (error) {
    $("takePhoto").disabled = false;
    $("takePhotoStatus").textContent = error.message;
  }
};

// Tare the scale.
$("tare").onclick = async () => {
  try {
    await api("/tare", { method: "POST" });
    $("hint").textContent = "Tare command sent to the scale.";
  } catch (error) {
    $("hint").textContent = error.message;
  }
};

// Manually correct the recognised food.
$("confirm").onclick = () => {
  const className = $("foodSelect").value;
  if (!className) {
    $("uploadStatus").textContent = "Choose a food from the list first.";
    return;
  }
  chooseFood(className);
};

// Identify the food in the latest scale photo (fallback when it wasn't
// recognised automatically, or to redo it with a corrected weight).
$("identifyScalePhoto").onclick = async () => {
  try {
    $("identifyScalePhoto").disabled = true;
    $("identifyScaleStatus").textContent = "Identifying food...";
    const weight = manualWeight ?? null;  // null: weight logged with the photo
    const result = await api("/photo/latest/identify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ weight_g: weight })
    });
    manualWeight = null;
    lastResultJson = JSON.stringify(result);
    displayResult(result);
    $("identifyScaleStatus").textContent = result.predictions?.length
      ? "Tap a guess to use it, then \"Add to meal\" below."
      : "No food recognised. Choose it from the list below.";
  } catch (error) {
    $("identifyScaleStatus").textContent = error.message;
  } finally {
    $("identifyScalePhoto").disabled = false;
  }
};

// Add the food and its measured weight to the meal.
$("add").onclick = async () => {
  if (!current) return;

  const className =
    current.selected_class ||
    current.predictions?.[0]?.class_name;

  const weight = effectiveWeight(current);
  if (!className || !(weight > 0)) return;

  try {
    await api("/meal/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        class_name: className,
        weight_g: weight
      })
    });

    await loadMeal();
    $("uploadStatus").textContent = "Food added to your meal.";
  } catch (error) {
    $("uploadStatus").textContent = error.message;
  }
};

async function start() {
  try {
    await loadFoods();
    await refresh();
    await refreshLiveWeight();
    await loadMeal();

    setInterval(refresh, 1500);
    setInterval(loadMeal, 5000);
    setInterval(refreshLiveWeight, 1000);

  } catch (error) {
    $("status").textContent = "Backend unavailable";
  }
}

start();
$("setWeight").onclick = () => {
  const manualValue = $("manualWeight").value.trim();

  let weight;

  if (manualValue !== "") {
    weight = Number(manualValue);

    if (!Number.isFinite(weight) || weight <= 0 || weight > 20000) {
      alert("Enter a weight between 1 and 20000 grams.");
      return;
    }

    manualWeight = weight;
    $("hint").textContent = "Manual weight set successfully.";

  } else {
    if (liveWeight === null || liveWeight <= 0) {
      alert("No live weight available. Put food on the scale or enter a weight manually.");
      return;
    }

    weight = liveWeight;
    manualWeight = weight;  // keep it, the next poll must not undo it
    $("hint").textContent = "Live scale weight selected.";
  }

  if (lastResultJson && lastResultJson !== "null") {
    // Redraw from a fresh copy so the nutrition is rescaled to the new weight.
    displayResult(JSON.parse(lastResultJson));
  } else {
    if (!current) current = {};
    current.weight_g = weight;
    $("weight").textContent = weight.toFixed(1);
  }
};